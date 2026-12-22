# SPDX-License-Identifier: Apache-2.0
#
# CTF05 fixture: zeniba_ctfstore in the shell of the CTF badge image, with
# every V1 extension (docs/ctf-store.md). Real packages run in both slots:
# which instance gets what and when, the Controls ticket, and requests
# across a stop, quiesce() and USB disk mode.
#
#   micropython -X heapsize=96M handover.py <src> <fakes> <volumes test dir>
#
# Prints "handover: ok".
import sys

import shellkit
from shellkit import A, BASE, FG, HOME, WK, check, h, press, run, select, shell, volume, z, zdc

V1 = ("zeniba_procman", "zeniba_prefs", "zeniba_files", "zeniba_netapi", "zeniba_power")
shellkit.EXTRA = shellkit.EXTRA + V1 + ("zeniba_wifi_page", "zeniba_keyboard", "zeniba_display", "zeniba_device",
                                        "zeniba_power_page", "zeniba_time_page", "zeniba_profile", "zeniba_system",
                                        "zeniba_ctfstore", "zeniba_mailbox")
EV_STORE = 0x4230
FULL = -5

# Records every EV_STORE and what it can import, at start and then.
PROBE = b"""OUT = []


def names():
    out = []
    try:
        import zeniba_ctfstore
        out.append("store")
    except ImportError:
        pass
    try:
        import zeniba_ctfcontrols
        out.append("controls")
    except ImportError:
        pass
    return out


def start(ctx):
    OUT.append(("start", names()))


def on_event(ctx, kind, arg):
    if kind == 0x4230:
        OUT.append((arg, names()))
"""

# The same as the ctf worker: an award on the hand-over, then its result.
CTF_WK = PROBE + b"""        import zeniba_ctfstore as st
        if arg == 0:
            st.award("s1", [["lease", 10]], "ada", "lease")
        elif arg == 1:  # later numbers are the fixture's
            OUT.append(st.result(arg))
"""

MANIFEST = (b'{"v": 1, "name": "CTF Controls", "worker": "worker.py", "service": "ctf", '
            b'"display": {"width": 160, "height": 120, "format": "rgb565"}}')
APPS = dict(BASE)
APPS.update({
    "apps/ctf/app.json": MANIFEST, "apps/ctf/main.py": PROBE, "apps/ctf/worker.py": CTF_WK,
    "apps/other/app.json": b'{"name": "Other", "worker": "worker.py"}', "apps/other/main.py": PROBE,
    "apps/other/worker.py": PROBE,
    "apps/ctf2/app.json": b'{"name": "ctf", "worker": "worker.py"}', "apps/ctf2/main.py": PROBE,
    "apps/ctf2/worker.py": PROBE,
})
RULES = [["lease", 10]]


def boot(fg, wk, files=APPS):
    volume(files, (fg, wk))
    sh = shell()
    run(sh, 100)
    return sh


def out(slot):
    m = z.modules(slot)
    return None if m is None else m["main" if slot == FG else "worker"].OUT


def given(slot):
    """The object handed to the instance in slot, or None."""
    m = z.modules(slot)
    return None if m is None else m.get(("zeniba_ctfcontrols", "zeniba_ctfstore")[slot])


def do(sh, fn, *args):
    n = fn(*args)
    for _ in range(20):
        sh.step()
    return given(WK).result(n)


def open_app(sh, label):
    if sh.mode == "app":
        press(sh, HOME)
    check(select(sh, label), "%s listed" % label)
    press(sh, A)
    run(sh, 50)


h.case("both slots of the package ctf")
sh = boot("ctf", "ctf")
check([e for e in sh.extensions if e in V1] == list(V1) and sh.extensions[-2:] == ["zeniba_ctfstore", "zeniba_mailbox"],
      "the shell attaches the V1 extensions, then the CTF's two (%r)"
      % (sh.extensions,))
check(out(WK) == [("start", []), (0, ["store"]), (1, ["store"]), True],
      "the worker gets the store after start(), with one event, and its award's result by event (%r)" % (out(WK),))
check(out(FG) == [("start", []), (0, ["controls"])], "the foreground gets the controls, with one event (%r)" % (out(FG),))
st, t = given(WK), given(FG).ticket()
check(len(t) == 8 and all(c in "0123456789abcdef" for c in t), "the ticket is 8 hex digits")
check(st.controls(t) is True, "the worker accepts it")
wrong = "%08x" % (int(t, 16) ^ 1)
check([st.controls(x) for x in (wrong, "", t + "0", t[:7], None, 0, t.encode(), [t])] == [False] * 8, "and nothing else")
check(not any(t in s for s in sh.logged.lines), "the ticket is not logged")
run(sh, 500)
check(len(out(WK)) == 4 and len(out(FG)) == 2 and given(WK) is st, "once per instance")
press(sh, HOME)
run(sh, 50)
check(z.phase(FG) == 3 and st.controls(t) is True, "HOME holds Controls, which still has the slot")
at_end = []
sh.on("notice", lambda n: at_end.append(st.controls(t)) if n[1] == FG and z.occupant(FG) != fg0 else None)
fg0 = z.occupant(FG)
open_app(sh, "clock")
check(at_end and not any(at_end) and st.controls(t) is False, "the ticket ends with its instance, before any later step (%r)" % (at_end,))
check(given(FG) is None, "another foreground gets nothing")
open_app(sh, "CTF Controls")
t2 = given(FG).ticket()
check(t2 != t and st.controls(t2) is True and st.controls(t) is False, "a new instance gets a new ticket, the old one stays dead")
check(z.occupant(WK) and given(WK) is st, "the worker keeps its store meanwhile")
check(sh.stop_slot(WK, z.occupant(WK)) and select(sh, "CTF Controls") is not None, "the worker stops")
if sh.mode == "app":
    press(sh, HOME)
check(select(sh, "CTF Controls"), "listed")
press(sh, shellkit.B)
run(sh, 100)
st = given(WK)
check(st is not None and given(FG).ticket() == t2 and st.controls(t2) is True,
      "the ticket outlives a worker: the next one accepts it")
check(sh.stop_slot(FG, z.occupant(FG)) and st.controls(t2) is False, "a stop ends the ticket")
h.down()

h.case("other packages")
sh = boot("other", "other")
run(sh, 200)
check(out(WK) == [("start", [])] and out(FG) == [("start", [])] and given(WK) is None and given(FG) is None,
      "another package gets no module and no event in either slot (%r %r)" % (out(WK), out(FG)))
h.down()
sh = boot("ctf2", "ctf2")
run(sh, 200)
check(given(WK) is None and given(FG) is None, "a package that is only called ctf gets nothing")
h.down()
sh = boot("ctf", "other")
check(given(FG) is not None and given(WK) is None and out(WK) == [("start", [])], "each slot is judged by its own package")
h.down()

h.case("a full event queue")
real, seen = z.post, []


def post(slot, gen, kind, arg):
    if kind == EV_STORE and len(seen) < 6:
        seen.append((slot, arg))
        return FULL
    return real(slot, gen, kind, arg)


z.post = post
try:
    sh = boot("ctf", "ctf")
finally:
    z.post = real
check(len(seen) == 6 and out(WK) == [("start", []), (0, ["store"]), (1, ["store"]), True]
      and out(FG) == [("start", []), (0, ["controls"])], "refused events come later, once (%r %r)" % (seen, out(WK)))
h.down()

h.case("a stop with requests waiting")
sh = boot("clock", "ctf")
st = given(WK)
ns = [st.award("s1", RULES, n, "lease") for n in ("bob", "cyd")]
sh.step()
check(sh.stop_slot(WK, z.occupant(WK)), "the worker stops at once")
run(sh, 100)
check(select(sh, "CTF Controls") or press(sh, HOME) or select(sh, "CTF Controls"), "listed")
press(sh, shellkit.B)
run(sh, 100)
new = given(WK)
check(new is not None and new is not st, "a new worker gets its own store")
check(out(WK) == [("start", []), (0, ["store"]), (1, ["store"]), False], "and no event of the old one (%r)" % (out(WK),))
got = [p[0] for p in do(sh, new.season, "s1")["players"]]
check(got == ["ada", "bob"], "the request that had run is kept, the waiting one is dropped (%r)" % (got,))
h.down()

h.case("quiesce, then start_defaults")
sh = boot("clock", "ctf")
st = given(WK)
st.award("s1", RULES, "bob", "lease")
d0 = h.digests()
check(sh.quiesce() and h.digests() == d0, "quiesce() stops the worker and runs none of its requests")
for _ in range(5):
    sh.step()
check(h.digests() == d0, "nor do later steps")
sh.start_defaults()
run(sh, 100)
check(given(WK) not in (None, st) and [p[0] for p in do(sh, given(WK).season, "s1")["players"]] == ["ada"],
      "the restarted worker has a new store and the saved awards")
h.down()

h.case("USB disk mode")
sh = boot("clock", "ctf")
st = given(WK)
tok = do(sh, st.settings)[1]
n = st.save_settings(b'{"version": 1}', tok)
d0 = None
press(sh, HOME, 1)
check(st.result(n) and do(sh, given(WK).settings)[0] == b'{"version": 1}', "a save before disk mode is on flash")
check(select(sh, "USB disk mode"), "listed")
st.save_settings(b'{"version": 2}', "none")
st.award("s1", RULES, "bob", "lease")
st.reset_season("s1")
ran = st._ran
try:
    press(sh, A)
    check(False, "disk mode did not reset")
except SystemExit:
    pass
check(st._ran == ran and zdc._sim_log()[3] == 1, "disk mode is entered with the waiting requests dropped")
h.down()
sh = shell()
run(sh, 100)
r = do(sh, given(WK).settings)
check(r[0] == b'{"version": 1}' and [p[0] for p in do(sh, given(WK).season, "s1")["players"]] == ["ada"],
      "after the reboot the acknowledged records are there")
h.down()

h.case("a worker that fails with a request waiting")
files = dict(APPS)
files["apps/ctf/worker.py"] = CTF_WK.replace(b"            OUT.append(st.result(arg))\n",
                                             b"            st.reset_season('s1')\n            raise ValueError('x')\n")
sh = boot("clock", "ctf", files)
run(sh, 100)
check(z.occupant(WK) == 0 and "ctf" in sh.worker_note.lower(), "the worker is gone (%r)" % sh.worker_note)
check(h.read("/zeniba/ctf/s-s1.json") != b"", "its award is kept and its waiting reset is not done")
check(z.occupant(FG) and sh.mode == "app", "the shell and the clock go on")

h.finish("handover")

# SPDX-License-Identifier: Apache-2.0
#
# CTF06 fixture: the mailbox in the shell of the CTF badge image, with every
# V1 extension and real packages (docs/ctf-mailbox.md). Who gets the object,
# what ends an unlock, the notice, and the Settings page "Citizen inbox"
# worked with the buttons.
#
#   micropython -X heapsize=96M mailshell.py <src> <fakes> <volumes test dir>
#
# Prints "mailshell: ok".
import shellkit
from shellkit import A, B, BASE, C, DOWN, FG, HOME, UP, WK, check, h, open_setting, press, run, select, shell, volume, z, zdc

V1 = ("zeniba_procman", "zeniba_prefs", "zeniba_files", "zeniba_netapi", "zeniba_power")
shellkit.EXTRA = shellkit.EXTRA + V1 + ("zeniba_wifi_page", "zeniba_keyboard", "zeniba_display", "zeniba_device",
                                        "zeniba_power_page", "zeniba_time_page", "zeniba_profile", "zeniba_system",
                                        "zeniba_ctfstore", "zeniba_mailbox")
EACCES, EINVAL = 13, 22
MINUTE = 60000
KEYS = {"U": UP, "D": DOWN, "A": A, "B": B}

# Citizen's part: after EV_STORE it takes the object, watches the count and
# tries to read message 1 on every event, EV_RESUMED included.
CITIZEN = b"""OUT = []


def start(ctx):
    try:
        import zeniba_mailbox
        OUT.append("early")
    except ImportError:
        OUT.append("start")


def on_event(ctx, kind, arg):
    if kind == 0x4210:  # the clock's
        return
    import zeniba_mailbox as box
    if kind == 0x4230:
        box.watch(0)
        OUT.append(("store", arg))
        return
    try:
        r = box.read(1)
    except OSError as e:
        r = e.errno
    OUT.append((kind, arg, r))
"""

# Any other part: what it can import, at start and on every event.
PROBE = b"""OUT = []


def names():
    out = []
    for n in ("zeniba_mailbox", "zeniba_ctfstore", "zeniba_ctfcontrols"):
        try:
            __import__(n)
            out.append(n)
        except ImportError:
            pass
    return out


def start(ctx):
    OUT.append(names())


def on_event(ctx, kind, arg):
    OUT.append((kind, names()))
"""

CTF_WK = b"""OUT = []


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    import zeniba_ctfstore as st
    if arg == 0:
        st.mail_limit(True, 50)
    else:
        try:
            OUT.append(st.result(arg))
        except OSError as e:
            OUT.append(e.errno)
"""
APPS = dict(BASE)
APPS.update({
    "apps/ctf/app.json": b'{"name": "CTF Controls", "worker": "worker.py"}', "apps/ctf/main.py": PROBE,
    "apps/ctf/worker.py": CTF_WK,
    "apps/citizen/app.json": b'{"name": "Citizen", "worker": "worker.py"}', "apps/citizen/main.py": CITIZEN,
    "apps/citizen/worker.py": PROBE,
    "apps/fake/app.json": b'{"name": "citizen", "worker": "worker.py"}', "apps/fake/main.py": PROBE,
    "apps/fake/worker.py": PROBE,
})
NOTE, CONTACT = "Zebrafish note", "quagga@example.org"
SUB = "00112233445566%02x"


def boot(fg, wk, files=APPS):
    volume(files, (fg, wk))
    sh = shell()
    run(sh, 100)
    return sh


def out(slot):
    m = z.modules(slot)
    return None if m is None else m["main" if slot == FG else "worker"].OUT


def box():
    """The object of the instance in the foreground slot, or None."""
    m = z.modules(FG)
    return None if m is None else m.get("zeniba_mailbox")


def errno(fn, *args):
    try:
        fn(*args)
    except OSError as e:
        return e.errno
    return None


def send(sh, i, note=NOTE, contact=CONTACT):
    st = z.modules(WK)["zeniba_ctfstore"]
    n = st.mail_append(note, contact, SUB % i)
    run(sh, 50)
    return out(WK)[-1]


def open_app(sh, label):
    if sh.mode == "app":
        press(sh, HOME)
    check(select(sh, label), "%s listed" % label)
    press(sh, A)
    run(sh, 50)


def set_pin(sh, pin):
    sh._mb = __import__("zeniba_mailbox")
    sh._mb.set_pin(pin)


h.case("who gets the mailbox")
sh = boot("citizen", "ctf")
check(sh.extensions[-1] == "zeniba_mailbox" and out(FG) == ["start", ("store", 0)], "Citizen gets it after start(), with one event (%r)" % (out(FG),))
first = box()
run(sh, 300)
check(box() is first and len(out(FG)) == 2, "once per instance")
set_pin(sh, "UDAB")
check(send(sh, 1) is True and send(sh, 1) is False, "a visitor's message is stored once")
check(out(FG)[2:] == [(0x4231, 0, EACCES)], "Citizen is told once that the count changed, and cannot read yet (%r)" % (out(FG),))
check(errno(first.list, 0, 9) == EACCES and first.unread() == 1, "but it knows the count")
h.down()
for fg, wk in (("fake", "fake"), ("ctf", "citizen")):
    sh = boot(fg, wk)
    run(sh, 200)
    seen = [e if type(e) is list else e[1] for s in (FG, WK) for e in out(s)]
    check(box() is None and z.modules(WK).get("zeniba_mailbox") is None and not any("zeniba_mailbox" in s for s in seen),
          "package %s in front and the worker of %s get no mailbox (%r)" % (fg, wk, seen))
    h.down()


# ---- what ends an unlock ----
def unlocked(files=APPS):
    """A boot with Citizen in front, one message and an open inbox."""
    sh = boot("citizen", "ctf", files)
    set_pin(sh, "UDAB")
    send(sh, 1)
    del out(FG)[:]
    b = box()
    check(b.unlock("UDAB") == 0 and b.read(1) == (NOTE, CONTACT), "open")
    return sh, b


h.case("the unlock and HOME")
sh, b = unlocked()
z.post(FG, z.occupant(FG), 0x4207, 1)
run(sh, 50)
check(out(FG)[-1] == (0x4207, 1, (NOTE, CONTACT)), "the running app reads while it is open")
press(sh, HOME)
run(sh, 50)
check(z.phase(FG) == 3 and b._t is None, "HOME locks it while the app is held")
check(select(sh, "Citizen"), "listed")
del out(FG)[:]
press(sh, A)
run(sh, 50)
check(box() is b and out(FG) == [(0x4202, 0, EACCES)], "and the resumed app finds it locked on its first event (%r)" % (out(FG),))
check(b.unlock("UDAB") == 0, "open again")
del out(FG)[:]
press(sh, HOME | A)
run(sh, 50)
check(sh.mode == "app" and box() is b and b._t is None and out(FG) == [(0x4202, 0, EACCES)],
      "HOME and A in one poll hold and resume it in one step, and it is locked (%r)" % (out(FG),))
check(b.unlock("UDAB") == 0, "and open again")
g = z.occupant(FG)
full = 0
while z.post(FG, g, 0x4207, full) == 0 and full < 200:
    full += 1
del out(FG)[:]
press(sh, HOME, 1)
check(select(sh, "Citizen"), "listed")
press(sh, A)
run(sh, 50)
late = [e for e in out(FG) if e[2] != EACCES]
check(full > 5 and len(late) < len(out(FG)) and out(FG)[-1][2] == EACCES, "also with a full event queue (%d queued, %d before HOME)" % (full, len(late)))
h.down()

h.case("the unlock and 60 seconds")
sh, b = unlocked()
run(sh, 59000)
b.read(1)
run(sh, 59000)
check(b._t is not None and b.unread() == 1, "each call starts them again")
run(sh, 1500)
check(b._t is None and errno(b.read, 1) == EACCES, "then it is locked")
h.down()

h.case("the unlock and another app")
sh, b = unlocked()
at_end = []
sh.on("notice", lambda n: at_end.append(errno(b.read, 1)) if n[1] == FG and z.occupant(FG) != g0 else None)
g0 = z.occupant(FG)
open_app(sh, "clock")
check(at_end and set(at_end) == {EACCES} and errno(b.read, 1) == EACCES, "it is over when the instance ends, before any later step (%r)" % (at_end,))
open_app(sh, "Citizen")
check(box() not in (None, b) and errno(box().read, 1) == EACCES, "a new instance of Citizen starts locked")
new = box()
check(new.unlock("UDAB") == 0 and errno(b.read, 1) == EACCES, "and its unlock does not open the old object")
check(sh.stop_slot(FG, z.occupant(FG)) and errno(new.read, 1) == EACCES, "a stop ends it")
check(sh.stop_slot(WK, z.occupant(WK)), "the worker stops")
open_app(sh, "Citizen")
check(box().unlock("UDAB") == 0 and box().read(1) == (NOTE, CONTACT), "with the worker stopped and no network the mail can be read")
h.down()

h.case("the unlock and sleep")
sh, b = unlocked()
check(sh.quiesce() and errno(b.read, 1) == EACCES, "quiesce() ends it")
sh.start_defaults()
run(sh, 100)
check(box() is not b and errno(box().read, 1) == EACCES, "after the wake Citizen starts locked")
check(box().unlock("UDAB") == 0, "open")
press(sh, HOME)
check(select(sh, "Sleep"), "listed")
b = box()
press(sh, A)
check(errno(b.read, 1) == EACCES and not z.occupant(FG), "so does the Sleep row")
h.down()

h.case("the unlock and USB disk mode")
sh, b = unlocked()
press(sh, HOME, 1)
check(select(sh, "USB disk mode"), "listed")
try:
    press(sh, A)
    check(False, "disk mode did not reset")
except SystemExit:
    pass
check(errno(b.read, 1) == EACCES and zdc._sim_log()[3] == 1, "disk mode is entered with the inbox locked")
h.down()
sh = shell()
run(sh, 100)
check(box().unread() == 1 and errno(box().read, 1) == EACCES, "after the reboot the message is there and locked")
h.down()

h.case("a Citizen that fails")
files = dict(APPS)
files["apps/citizen/main.py"] = CITIZEN.replace(b"    try:\n        r = box.read(1)\n", b"    if arg == 7:\n        raise ValueError(box.read(1)[0][:0])\n    try:\n        r = box.read(1)\n")
sh, b = unlocked(files)
z.post(FG, z.occupant(FG), 0x4207, 7)
run(sh, 100)
check(sh.mode == "launcher" and errno(b.read, 1) == EACCES, "a crash ends the unlock (%r)" % (sh.reason,))
h.down()

h.case("the ways of a visitor")
sh, b = unlocked()
st = z.modules(WK)["zeniba_ctfstore"]
out(WK)[:] = []
for name in ("../mail/index", "../../../zeniba/mail/m-1", "/zeniba/mail/m-1", "m-1", "index"):
    errs = (errno(st.page, name), errno(st.season, name), errno(st.reset_season, name))
    check(errs == (EINVAL,) * 3 or name in ("m-1", "index"), "no page and no season is called %r" % name)
    if errs[0] is None:
        run(sh, 50)
check(all(r in (None, {"rules": None, "players": []}) for r in out(WK)), "and names that are allowed find nothing (%r)" % (out(WK),))
check(b.read(1) == (NOTE, CONTACT), "the message is as it was")
h.down()


# ---- the Settings page ----
def enter(sh, pin, done=True):
    for c in pin:
        press(sh, KEYS[c])
    if done:
        press(sh, C)


def page(sh):
    """(stage, message of the page)."""
    p = sh.screens["citizeninbox"][0]
    return p.stage, p.text


def shown(sh):
    return shellkit.last_shell_text()


h.case("the page sets a PIN")
sh = boot("citizen", "ctf")
mb = __import__("zeniba_mailbox")
send(sh, 1)
press(sh, HOME)
check(open_setting(sh, "Citizen inbox") and "Set PIN" in shown(sh) and "Messages 1, unread 1" in shown(sh), "the page opens from Settings (%s)" % shown(sh))
t0 = z._ticks_ms()
press(sh, A)
enter(sh, "UDA")
check(page(sh) == (0, "") and not box().has_pin(), "C with three presses goes back and sets nothing")
real = mb.set_pin


def refused_first(pin):
    raise OSError(5)


mb.set_pin = refused_first
press(sh, A)
enter(sh, "UDAB")
enter(sh, "UDAB")
mb.set_pin = real
check(page(sh) == (0, "Failed. Try the new PIN."), "a first PIN that failed has no old one (%r)" % (page(sh),))
press(sh, A)
enter(sh, "UDAB")
check(page(sh)[0] == mb.AGAIN, "four presses and C ask again")
enter(sh, "UDAA")
check(page(sh)[0] == mb.NEW and "differ" in page(sh)[1] and not box().has_pin(), "a second entry that differs sets nothing")
enter(sh, "UDAB")
enter(sh, "UDAB")
check(page(sh) == (0, "PIN saved.") and box().has_pin() and "Change PIN" in shown(sh), "the same twice sets the PIN (%r)" % (page(sh),))
press(sh, A)
check(page(sh)[0] == mb.OLD, "a change asks for the old PIN first")
enter(sh, "BBBB")
check(page(sh) == (mb.OLD, "Wrong PIN."), "a wrong one goes no further")
enter(sh, "UDAB")
check(page(sh)[0] == mb.NEW, "the right one does")
enter(sh, "UUUUDDDDAA")
enter(sh, "UUUUDDDD")
check(page(sh) == (0, "PIN saved."), "a ninth press is not taken")
stars = [s for f in shellkit.shell_frames(t0) for s in f if "*" in s]
check("*" * 8 in stars and not any(set(s) <= set("UDAB") and len(s) > 1 for f in shellkit.shell_frames(t0) for s in f),
      "the screen shows a star for each press and no PIN")
real = mb.set_pin


def refused(pin):
    raise OSError(5)


mb.set_pin = refused
press(sh, A)
for pin in ("UUUUDDDD", "AAAA", "AAAA"):
    enter(sh, pin)
mb.set_pin = real
check(page(sh) == (0, "Failed. Try the old and the new PIN."), "a failed change may have been stored, and the page says so (%r)" % (page(sh),))
press(sh, HOME)
check(sh.mode == "launcher", "HOME leaves")
open_app(sh, "Citizen")
check(box().unlock("UDAB") == -1 and box().unlock("UUUUDDDD") == 0, "Citizen opens with the new PIN only")

print("-- the page counts attempts with Citizen's")
b = box()
check([b.unlock("AAAA") for _ in range(3)] == [-1] * 3, "three wrong ones in Citizen")
press(sh, HOME)
open_setting(sh, "Citizen inbox")
press(sh, A)
enter(sh, "BBBB")
enter(sh, "BBBB")
enter(sh, "UUUUDDDD")
check(page(sh)[0] == mb.OLD and page(sh)[1].startswith("Locked for "), "two on the page lock both (%r)" % (page(sh),))
check(b.unlock("UUUUDDDD") > 4 * MINUTE, "also Citizen")
enter(sh, "UD", False)
p = sh.screens["citizeninbox"][0]
check(p.pin == "UD", "a PIN is half entered")
run(sh, MINUTE + 1000)
check(page(sh)[0] == 0 and p.pin == "" and sh.mode == "citizeninbox", "after 60 seconds without a press the page forgets it")
run(sh, 4 * MINUTE)
press(sh, A)
enter(sh, "UD", False)
press(sh, HOME)
run(sh, 20)
check(sh.mode == "launcher" and p.pin == p.first == "" and p.stage == 0, "and so when HOME leaves it")

print("-- the page resets")
open_setting(sh, "Citizen inbox")
press(sh, DOWN)
press(sh, A)
check(page(sh)[0] == mb.RESET and "Messages 1, unread 1" in shown(sh), "a reset asks first (%s)" % shown(sh))
for k in (B, UP, DOWN):
    press(sh, k)
check(page(sh)[0] == mb.RESET and b.unread() == 1, "other buttons do nothing")
press(sh, C)
check(page(sh)[0] == 0 and b.has_pin() and b.unread() == 1, "C goes back and deletes nothing")
press(sh, DOWN)
press(sh, A)
run(sh, MINUTE + 1000)
check(page(sh)[0] == 0 and b.unread() == 1, "nor does waiting")
press(sh, DOWN)
shellkit.board._hold(A, 5000)
run(sh, 6000)
check(page(sh)[0] == mb.RESET and b.unread() == 1, "an A held from the page before does not confirm")
press(sh, A)
check(page(sh) == (0, "PIN and messages deleted.") and b.unread() == 0 and not b.has_pin() and mb.cs.mailbox()[2] == [],
      "A deletes the PIN and every message (%r)" % (page(sh),))
check(send(sh, 1) is False and send(sh, 2) is True, "a deleted submission stays known, a new one is stored")
with open(mb.cs.MAIL_INDEX, "wb") as f:
    f.write(b"damaged")
mb.cs._unread[0] = None
press(sh, C)
press(sh, HOME)
check(open_setting(sh, "Citizen inbox") and "Cannot read the messages" in shown(sh), "the page tells of a damaged index")
press(sh, A)
check(page(sh) == (0, "Cannot read the PIN."), "and sets no PIN over it")
press(sh, DOWN)
press(sh, A)
press(sh, A)
check(page(sh) == (0, "PIN and messages deleted.") and b.unread() == 0, "a reset repairs it")
lines = " ".join(sh.logged.lines)
check(not any(w in lines for w in (NOTE, CONTACT, "UDAB", "UUUUDDDD", "BBBB", SUB[:14])), "no log line has text, contact, PIN or ID")
check(not any(w in s for f in shellkit.shell_frames() for s in f for w in (NOTE, CONTACT)), "and no screen of the shell has text or contact")
events = repr(sh.events)
check(not any(w in events for w in (NOTE, CONTACT, "UDAB", "UUUUDDDD")), "nor do the shell's events")

h.finish("mailshell")

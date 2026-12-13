# SPDX-License-Identifier: Apache-2.0
#
# SET08 fixture: the Profile page, its keyboard edits, the "profile"
# section of the shared preference file and the zeniba_wearer snapshots
# for apps (docs/profile.md), on the U03 image's modules. The apps are real
# packages run by the loader in both slots; they record what they read.
#
#   micropython -X heapsize=96M profile.py <src> <fakes> <volumes test dir>
#
# Prints "profile: ok". With ZENIBA_SHOTS set it also prints the draw calls
# of each named frame, one "SHOT" line each, for the preview.
import json
import os
import sys

import shellkit
from shellkit import (A, B, BASE, C, DOWN, FG, HOME, UP, WK, board, check, h, last_shell_text, press, rp2,  # noqa: F401
                      run, select, shell, shell_frames, volume, z)

shellkit.EXTRA = shellkit.EXTRA + ("zeniba_prefs", "zeniba_files", "zeniba_display", "zeniba_device",
                                   "zeniba_power_page", "zeniba_keyboard", "zeniba_profile")
SHOTS = os.getenv("ZENIBA_SHOTS")
FILE = "/zeniba/device.json"
W, H = 160, 120
EV_WEARER = 0x4220
# Synthetic values. No log line, event or error may hold any of them.
NAME = "Ada Q. Example"
ORG = "Example Lab"
CONTACT = "ada@example.invalid"
DEVICE = "badge-7"
LONG = "Maximiliana Q. Longname-X"  # 25 characters: one over the limit
SECRETS = (NAME, ORG, CONTACT, DEVICE, LONG[:24], "Example", "example.invalid")

FG_APP = b"""import _zeniba as z
OUT = []
W = []


def start(ctx):
    try:
        import zeniba_wearer
        OUT.append(("start", zeniba_wearer.get("name")))
    except ImportError:
        OUT.append(("start", None))


def on_event(ctx, kind, arg):
    if kind == 0x4220:
        import zeniba_wearer as w
        W[:] = [w]
        OUT.append((arg, w.shared(), w.get("name"), w.get("contact"), w.get("device"), w.profile()))
"""

# The same, then it tries to change what it was given.
MEDDLER = FG_APP.replace(b"""w.profile()))
""", b"""w.profile()))
    if kind == 0x4220 and arg == 1:
        w.profile()["name"] = "meddled"
        OUT.append(("copy", w.get("name")))
        g = type(w).get.__globals__
        OUT.append(("globals", sorted(g.keys())))
        g["_c"][0]["name"] = "meddled"
        type(w).get = lambda self, field: "meddled"
        w.shared = lambda: False
""")

WK_APP = b"""OUT = []


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    if kind == 0x4220:
        import zeniba_wearer as w
        OUT.append((arg, w.shared(), w.get("name"), w.get("contact"), w.profile()))
"""

APPS = dict(BASE)
APPS.update({
    "apps/wear/main.py": FG_APP,
    "apps/meddler/main.py": MEDDLER,
    "apps/wearwk/app.json": b'{"worker": "worker.py"}',
    "apps/wearwk/worker.py": WK_APP,
})


def pp():
    return sys.modules["zeniba_profile"]


def store(rec):
    try:
        os.mkdir("/zeniba")
    except OSError:
        pass
    with open(FILE, "wb") as f:
        f.write(rec if isinstance(rec, bytes) else json.dumps(rec).encode())


def stored():
    try:
        return json.loads(h.read(FILE))
    except OSError:
        return None


def boot(selection=("wear", "wearwk"), rec=None, **state):
    volume(APPS, selection)
    if rec is not None:
        shellkit.boot()
        store(rec)
        h.down()
    sh = shell(**state)
    run(sh, 200)
    return sh


def to_launcher(sh):
    if sh.mode == "app":
        press(sh, HOME)
    elif sh.mode != "launcher":
        sh.open_launcher("")


def page(sh, row=0):
    to_launcher(sh)
    check(shellkit.open_setting(sh, "Profile") and sh.mode == "profile", "Profile opens from Settings (%r)" % sh.mode)
    for _ in range(row):
        press(sh, DOWN)
    return sh.screens["profile"][0]


def out(slot):
    m = z.modules(slot)
    key = "main" if slot == FG else "worker"
    return None if m is None or key not in m else m[key].OUT


def wearer(slot):
    m = z.modules(slot)
    return None if m is None else m.get("zeniba_wearer")


def resume(sh):
    """Back to the held foreground, which then takes its queued events."""
    check(sh.resume(), "the held foreground resumes")
    run(sh, 200)


def launch(sh, label):
    to_launcher(sh)
    check(select(sh, label), "%s listed" % label)
    press(sh, A)
    run(sh, 300)


# ---- frames (the rules of experiment/candidate/test/console.py) ----

def box(op):
    if op[0] == "fill":
        return op[1], op[2], op[1] + op[3], op[2] + op[4]
    return op[1], op[2], op[1] + (len(op[3]) * 6 - 1) * op[4], op[2] + 7 * op[4]


def meets(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def inside(a, b):
    return b[0] <= a[0] and b[1] <= a[1] and a[2] <= b[2] and a[3] <= b[3]


def luminance(c):
    total = 0
    for value, top, weight in ((c >> 11, 31, 0.2126), (c >> 5 & 63, 63, 0.7152), (c & 31, 31, 0.0722)):
        v = value / top
        total += weight * (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4)
    return total


def contrast(a, b):
    a, b = luminance(a), luminance(b)
    return (max(a, b) + 0.05) / (min(a, b) + 0.05)


def faults(ops):
    bad = []
    if not ops or ops[0][:5] != ("fill", 0, 0, W, H):
        return ["the frame does not start with a full clear"]
    texts = []
    for i, op in enumerate(ops):
        b = box(op)
        if not inside(b, (0, 0, W, H)):
            bad.append("outside the panel: %r" % (op,))
        if op[0] == "fill":
            bad += ["painted over: %r" % (t,) for t in texts if meets(box(t), b)]
            continue
        s = op[3]
        if not s or [c for c in s if not " " <= c <= "~"]:
            bad.append("not printable: %r" % (s,))
        if len(s) * op[4] > 26:
            bad.append("wider than 26 columns: %r" % (s,))
        bad += ["overlap: %r %r" % (t[3], s) for t in texts if meets(box(t), b)]
        under = [f for f in ops[:i] if f[0] == "fill" and meets(box(f), b)][-1]
        if not inside(b, box(under)):
            bad.append("across an edge: %r" % (op,))
        elif contrast(op[5], under[5]) < 4.5:
            bad.append("contrast %.1f: %r" % (contrast(op[5], under[5]), op))
        texts.append(op)
    return bad


def shot(name):
    ops = board._state["shown"]
    bad = faults(ops)
    check(not bad, "%s: inside the panel, 26 columns, no overlap, readable (%r)" % (name, bad[:2]))
    if SHOTS:
        for o in ops:
            if o[0] == "fill":
                print("SHOT F %d %d %d %d %d" % o[1:])
            else:
                print("SHOT T %d %d %d %d %s" % (o[1], o[2], o[4], o[5], o[3]))
        print("SHOT P " + name)


# ---- typing with real presses ----

def path(kb, target):
    """The presses that bring kb's cursor to target (a character or an
    action name), searched over moves and the page key."""
    import zeniba_keyboard as zk
    m = zk.Keyboard("m", limit=1)
    want = zk.SPACE if target == " " else target
    first = (kb.page, kb.row, kb.col, kb._x)
    seen = {first: None}
    todo = [first]
    while todo:
        st = todo.pop(0)
        m.page, m.row, m.col, m._x = st
        if m.at() == want:
            p = []
            while seen[st] is not None:
                st, mask = seen[st]
                p.append(mask)
            p.reverse()
            return p
        for mask in (UP, DOWN, A, C, B):
            m.page, m.row, m.col, m._x = st
            if mask == B:
                if m.at() != zk.PAGE:
                    continue
                m._press(None)
            else:
                m.key(None, mask)
            nxt = (m.page, m.row, m.col, m._x)
            if nxt not in seen:
                seen[nxt] = (st, mask)
                todo.append(nxt)
    return None


def go(sh, kb, target):
    for mask in path(kb, target):
        press(sh, mask)


def type_text(sh, text):
    kb = pp().KEYS.kb
    for ch in text:
        go(sh, kb, ch)
        press(sh, B)


def erase(sh):
    kb = pp().KEYS.kb
    go(sh, kb, "bksp")
    while len(kb):
        press(sh, B)


def done(sh):
    go(sh, pp().KEYS.kb, "done")
    press(sh, B)


def edit(sh, row, text, keep=False):
    """A on the row, erase what is there unless keep, type text, Done."""
    scr = page(sh, row)
    press(sh, A)
    check(sh.mode == "profilekb", "A opens the keyboard (%r)" % sh.mode)
    if not keep:
        erase(sh)
    type_text(sh, text)
    done(sh)
    return scr


def no_secrets(sh, what):
    seen = list(sh.logged.lines) + [repr(e) for e in sh.events]
    leaked = [s for s in seen for v in SECRETS if v in s]
    check(not leaked, "no log line or event holds a field's text: %s (%r)" % (what, leaked[:2]))


# ---- cases ----

def case_page():
    h.case("profile: page 50, empty and off without a file, nothing written; long names fit")
    sh = boot()
    to_launcher(sh)
    check(select(sh, "Settings"), "Settings listed")
    press(sh, A)
    labels = [i.label for i in sh.screens["settings"][0].items(sh)]
    i = labels.index("Profile") if "Profile" in labels else -1
    check(i > 0 and labels[i - 1] == "Set clock" and labels[i + 1:] == ["Boot apps"],
          "Profile is page 50, after Set clock (%r)" % (labels,))
    check(pp().PREFS.values == {"n": "", "o": "", "c": "", "d": "", "s": False} and stored() is None,
          "no file: sharing off and apps get nothing (%r)" % (pp().PREFS.values,))
    check(wearer(FG) is None and wearer(WK) is None and out(FG) == [("start", None)] and out(WK) == [],
          "with sharing off no app gets zeniba_wearer (%r %r)" % (out(FG), out(WK)))
    w0 = h.writes()
    scr = page(sh)
    text = last_shell_text()
    check("PROFILE" in text and "Name" in text and "Share with apps Off" in text and "Not set" in text,
          "the page lists the fields and sharing off (%r)" % (text,))
    shot("profile-empty")
    for _ in range(5):
        press(sh, DOWN)
    check(scr.sel == 0, "UP/DOWN wrap over five rows (%d)" % scr.sel)
    check(h.writes() == w0, "looking writes nothing")
    press(sh, C)
    check(sh.mode == "settings" and ">Profile" in last_shell_text(), "C goes back to its row")
    press(sh, A)
    press(sh, HOME)
    check(sh.mode == "launcher", "HOME goes to the launcher")
    h.down()

    sh = boot(rec={"v": 1, "profile": {"n": LONG[:24], "o": "O" * 24, "c": "c" * 40, "d": "D" * 16}})
    scr = page(sh)
    shot("profile-long")
    for i in range(4):
        text = last_shell_text()
        check(".." in text, "a long value is cut on its row (%r)" % (text,))
        shot("profile-long-%d" % i)
        press(sh, DOWN)
    press(sh, UP)
    rows = [o[3] for o in board._state["shown"] if o[0] == "text" and o[2] >= 93 and o[2] < 109]
    check("".join(rows) == "D" * 16, "the detail shows the whole value (%r)" % (rows,))
    press(sh, UP)
    rows = [o[3] for o in board._state["shown"] if o[0] == "text" and o[2] >= 93 and o[2] < 109]
    check("".join(rows) == "c" * 40, "a 40 character contact shows whole on two lines (%r)" % (rows,))
    h.down()

    h.case("profile: a bad section or field reads as empty")
    for sec, want in (({"n": "x" * 25}, ""), ({"n": 7}, ""), ({"n": "a\x07b"}, ""), ({"n": "café"}, ""),
                      ({"n": "Ok"}, "Ok"), (5, "")):
        sh = boot(rec={"v": 1, "profile": sec})
        got = pp().PREFS.get("n")
        check(got == want, "%r reads as %r (%r)" % (sec, want, got))
        if sec == {"n": "x" * 25}:
            check(got == "", "a name over its limit reads as empty")
        if sec == {"n": "a\x07b"}:
            check(got == "", "a field with a control character reads as empty")
        h.down()


def case_edit():
    h.case("profile: edit, cancel, clear and persist; other sections stay")
    sh = boot(rec={"v": 1, "display": {"level": 96}, "time": {"off": 60}, "future": {"x": 1}})
    scr = edit(sh, 0, NAME)
    check(sh.mode == "profile" and scr.good and scr.message == "Saved.", "Done saves (%r)" % (scr.message,))
    check(stored() == {"v": 1, "display": {"level": 96}, "time": {"off": 60}, "future": {"x": 1},
                       "profile": {"n": NAME, "o": "", "c": "", "d": "", "s": False}},
          "the name is saved beside the other sections (%r)" % (stored(),))
    check(sh.logged.has("profile saved: n (14 chars)"), "the log names the field and its length")
    shot("profile-saved")
    edit(sh, 1, ORG)
    edit(sh, 2, CONTACT)
    edit(sh, 3, DEVICE)
    check(stored()["profile"] == {"n": NAME, "o": ORG, "c": CONTACT, "d": DEVICE, "s": False}, "all four saved")
    check(DEVICE not in repr(sh.svc and getattr(sh.svc, "__dict__", "")) and
          not [s for s in shellkit.dev.log if DEVICE in repr(s)],
          "the device name reaches no network code")
    sh = shell()
    run(sh, 100)
    check(pp().PREFS.values == {"n": NAME, "o": ORG, "c": CONTACT, "d": DEVICE, "s": False},
          "kept over a reboot (%r)" % (pp().PREFS.values,))
    scr = page(sh)
    check(NAME in last_shell_text(), "the page shows the saved name")
    shot("profile-full")
    w0 = h.writes()
    press(sh, A)
    type_text(sh, "zz")
    shot("profile-keyboard")
    press(sh, HOME)
    check(sh.mode == "profilekb", "HOME after typing asks first")
    press(sh, B)
    check(sh.mode == "profile" and pp().PREFS.get("n") == NAME and h.writes() == w0,
          "discard keeps the saved name and writes nothing (%r)" % (scr.message,))
    press(sh, A)
    press(sh, HOME)
    check(sh.mode == "profile" and scr.message == "Kept.", "HOME with nothing typed goes back at once")
    edit(sh, 0, "", keep=True)
    check(scr.message == "Unchanged; nothing written." and h.writes() == w0, "the same name writes nothing")
    edit(sh, 0, "  Bo  ")
    check(pp().PREFS.get("n") == "Bo", "spaces around a name are dropped (%r)" % (pp().PREFS.get("n"),))
    scr = page(sh)
    press(sh, A)
    erase(sh)
    type_text(sh, LONG)
    kb = pp().KEYS.kb
    check(len(kb) == 24 and "Limit: 24" in kb.note, "the 25th character of a name is refused (%d)" % len(kb))
    shot("profile-keyboard-limit")
    done(sh)
    check(pp().PREFS.get("n") == LONG[:24], "24 characters are saved")
    edit(sh, 0, "")
    check(pp().PREFS.get("n") == "" and stored()["profile"]["n"] == "", "an empty Done clears the field")
    edit(sh, 0, NAME)

    # B twice clears; anything between keeps.
    scr = page(sh, 2)
    w0 = h.writes()
    press(sh, B)
    check(pp().PREFS.get("c") == CONTACT and "B again clears Contact" in scr.message and h.writes() == w0,
          "one B does not clear (%r)" % (scr.message,))
    shot("profile-clear")
    press(sh, DOWN)
    press(sh, UP)
    press(sh, B)
    check(pp().PREFS.get("c") == CONTACT, "a move in between disarms")
    press(sh, B)
    check(pp().PREFS.get("c") == "" and scr.message == "Contact cleared." and stored()["profile"]["c"] == "",
          "B twice clears the contact (%r)" % (scr.message,))
    w0 = h.writes()
    press(sh, B)
    press(sh, B)
    check(h.writes() == w0, "B on an empty field does nothing")
    no_secrets(sh, "edits")
    h.down()


def case_failures():
    h.case("profile: a failed write and a full file change nothing")
    sh = boot(rec={"v": 1, "display": {"level": 96}})
    edit(sh, 0, NAME)
    before = h.read(FILE)
    scr = page(sh)
    press(sh, A)
    erase(sh)
    type_text(sh, "Eve")
    rp2.refuse["after"], rp2.refuse["count"] = 0, 10 ** 6
    done(sh)
    rp2.refuse["count"] = 0
    check(not scr.good and scr.message.startswith("Not saved") and pp().PREFS.get("n") == NAME,
          "a refused write: Not saved, the old name in use (%r)" % (scr.message,))
    check(h.read(FILE) == before, "and in the file")
    shot("profile-not-saved")
    h.down()

    pad = "p" * (2048 - 80)
    sh = boot(rec={"v": 1, "other": {"pad": pad}})
    scr = edit(sh, 2, CONTACT)
    check(not scr.good and "larger than 2048" in scr.message and pp().PREFS.get("c") == "",
          "a field that would pass 2048 bytes is refused (%r)" % (scr.message,))
    check(stored() == {"v": 1, "other": {"pad": pad}}, "the other section stays whole")
    no_secrets(sh, "failures")
    h.down()

    sh = boot(rec=b"{not json")
    check(pp().PREFS.values["n"] == "" and "malformed" in pp().PREFS.reason, "a malformed file reads as empty")
    edit(sh, 0, NAME)
    check(stored() == {"v": 1, "profile": {"n": NAME, "o": "", "c": "", "d": "", "s": False}},
          "a save replaces a malformed file")
    h.down()


def turn_on(sh):
    scr = page(sh, 4)
    press(sh, A)
    return scr


def case_share():
    h.case("profile: sharing asks first; apps get a snapshot in both slots")
    sh = boot(rec={"v": 1, "profile": {"n": NAME, "c": CONTACT, "d": DEVICE}})
    check(out(FG) == [("start", None)] and wearer(FG) is None and wearer(WK) is None,
          "with sharing off no app gets zeniba_wearer")
    scr = turn_on(sh)
    check(sh.mode == "profileshare" and pp().PREFS.get("s") is False, "A on Share asks first (%r)" % sh.mode)
    text = last_shell_text()
    check("may keep a copy" in text and "trust" in text, "the question says apps may keep a copy (%r)" % (text,))
    shot("profile-share")
    press(sh, B)
    check(sh.mode == "profile" and pp().PREFS.get("s") is False and stored()["profile"].get("s") is None,
          "B keeps it off")
    press(sh, A)
    sh.repeating = True
    try:
        press(sh, A)
    finally:
        sh.repeating = False
    check(pp().PREFS.get("s") is False, "a held A does not turn sharing on")
    press(sh, A)
    press(sh, A)
    run(sh, 100)
    check(pp().PREFS.get("s") is True and stored()["profile"]["s"] is True and scr.message == "Shared with apps.",
          "a fresh A shares, saved (%r)" % (scr.message,))
    shot("profile-shared")
    resume(sh)
    want = {"name": NAME, "org": "", "contact": CONTACT, "device": DEVICE}
    check(out(FG)[-1:] == [(1, True, NAME, CONTACT, DEVICE, want)],
          "the foreground gets EV_WEARER and reads the snapshot (%r)" % (out(FG),))
    check(out(WK)[-1:] == [(1, True, NAME, CONTACT, want)], "the worker gets the snapshot too (%r)" % (out(WK),))
    fw, ww = wearer(FG), wearer(WK)
    check(fw is not None and ww is not None and fw is not ww and type(fw) is not type(ww),
          "each slot has its own facade and class")
    check(sorted(type(fw).get.__globals__.keys()) == ["Wearer", "_c", "w"],
          "the facade's globals hold its cell and nothing else (%r)" % (sorted(type(fw).get.__globals__.keys()),))
    check(EV_WEARER == pp().EV_WEARER and EV_WEARER not in (0x4201, 0x4202, 0x4210, 0x4E10, 0x4E01, 0x4E02),
          "EV_WEARER is its own event")

    # A change reaches running apps; Off revokes at once.
    n = len(out(FG)), len(out(WK))
    edit(sh, 0, "Bea")
    resume(sh)
    check(out(FG)[-1][2] == "Bea" and out(WK)[-1][2] == "Bea" and len(out(FG)) == n[0] + 1,
          "a change reaches running apps, with one EV_WEARER each (%r)" % (out(FG)[n[0]:],))
    check(wearer(FG) is fw and wearer(WK) is ww, "the same facade, a new snapshot")
    pp().stop_sharing(sh)
    check(not fw.shared() and fw.get("name") == "" and ww.profile() == {} and not ww.shared(),
          "Off is revoked at once, before the next step")
    resume(sh)
    check(out(FG)[-1][:3] == (0, False, "") and out(WK)[-1][:3] == (0, False, ""),
          "the apps get EV_WEARER with 0 (%r %r)" % (out(FG)[-1], out(WK)[-1]))
    check(stored()["profile"]["s"] is False, "Off is saved")
    launch(sh, "clock")
    launch(sh, "wear")
    check(wearer(FG) is None and out(FG) == [("start", None)], "a new app while off gets nothing")
    turn_on(sh)
    press(sh, A)
    resume(sh)
    check(out(FG)[-1][:3] == (1, True, "Bea") and wearer(FG) is not fw, "on again: the new app gets a new facade")
    sh = shell()
    run(sh, 300)
    check(out(FG)[-1][:3] == (1, True, "Bea") and out(WK)[-1][:3] == (1, True, "Bea"),
          "after a reboot both apps get it again (%r %r)" % (out(FG), out(WK)))
    no_secrets(sh, "sharing")
    h.down()


def case_isolation():
    h.case("profile: what an app does to its snapshot stays in that app")
    sh = boot(selection=("meddler", "wearwk"), rec={"v": 1, "profile": {"n": NAME, "s": True}})
    o = out(FG)
    check(("copy", NAME) in o, "a dict from profile() is a copy (%r)" % (o,))
    check(("globals", ["Wearer", "_c", "w"]) in o, "the app sees only its own cell in the facade's globals")
    ww = wearer(WK)
    check(ww.get("name") == NAME and ww.shared() and out(WK)[-1][2] == NAME,
          "the meddling reaches no other app (%r)" % (ww.get("name"),))
    check(pp().PREFS.get("n") == NAME and stored()["profile"]["n"] == NAME, "nor the settings")
    edit(sh, 1, ORG)
    run(sh, 100)
    check(ww.get("org") == ORG and ww.get("name") == NAME, "a later change reaches the worker untouched")
    h.down()


def case_queue():
    h.case("profile: a full queue gets the event on a later step")
    sh = boot(rec={"v": 1, "profile": {"n": NAME}})
    real = z.post
    calls = []

    def full(slot, gen, kind, arg):
        calls.append(kind)
        return -5 if kind == EV_WEARER and calls.count(EV_WEARER) <= 2 else real(slot, gen, kind, arg)

    z.post = full
    try:
        turn_on(sh)
        press(sh, A)
        resume(sh)
    finally:
        z.post = real
    check(calls.count(EV_WEARER) >= 3 and out(FG)[-1][:3] == (1, True, NAME),
          "a full queue gets the event on a later step (%r)" % (out(FG),))
    h.down()


def case_reset():
    h.case("profile: reset() for SET10 clears the section and revokes; a failed Off still stops sharing")
    sh = boot(rec={"v": 1, "display": {"level": 48}, "profile": {"n": NAME, "s": True}})
    fw = wearer(FG)
    check(fw is not None and fw.get("name") == NAME, "shared from the file")
    pp().reset(sh)
    check(not fw.shared(), "reset() revokes the snapshots at once")
    check(stored() == {"v": 1, "display": {"level": 48}}, "reset() removes the profile section (%r)" % (stored(),))
    run(sh, 100)
    check(out(FG)[-1][:2] == (0, False) and pp().PREFS.get("n") == "", "the app is told; the fields are empty")
    h.down()

    sh = boot(rec={"v": 1, "profile": {"n": NAME, "s": True}})
    fw = wearer(FG)
    scr = page(sh, 4)
    rp2.refuse["after"], rp2.refuse["count"] = 0, 10 ** 6
    press(sh, A)
    rp2.refuse["count"] = 0
    run(sh, 100)
    check(not scr.good and "Off until restart" in scr.message and not fw.shared() and pp().PREFS.get("s") is False,
          "a failed Off still stops sharing (%r)" % (scr.message,))
    check(stored()["profile"]["s"] is True, "the file still says on")
    no_secrets(sh, "reset")
    h.down()

    sh = boot(rec={"v": 1, "profile": {"n": NAME, "s": True}})
    fw = wearer(FG)
    rp2.refuse["after"], rp2.refuse["count"] = 0, 10 ** 6
    try:
        pp().reset(sh)
        check(False, "a reset that cannot write raises")
    except OSError:
        pass
    rp2.refuse["count"] = 0
    run(sh, 100)
    check(pp().PREFS.get("s") is False and not fw.shared() and stored()["profile"]["n"] == NAME,
          "and a failed reset() leaves sharing off")
    h.down()


case_page()
case_edit()
case_failures()
case_share()
case_isolation()
case_queue()
case_reset()
h.finish("profile")

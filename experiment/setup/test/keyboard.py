# SPDX-License-Identifier: Apache-2.0
#
# SET02 fixture: the on-screen keyboard (docs/keyboard.md), driven through
# the U01 shell as a screen with button presses, and drawn with zeniba_ui
# and the board stand-in. Each presented frame is checked as the UI01
# console fixture checks the shell's screens:
#
#   micropython -X heapsize=96M keyboard.py <src> <fakes> <volumes test dir>
#
# Prints "keyboard: ok". With ZENIBA_SHOTS set it also prints the draw calls
# of each named frame, one "SHOT" line each, for the preview.
import os

import shellkit
from shellkit import A, B, BASE, C, DOWN, HOME, UP, board, check, h, press, shell, volume  # noqa: F401

shellkit.EXTRA = shellkit.EXTRA + ("zeniba_keyboard",)
SHOTS = os.getenv("ZENIBA_SHOTS")
W, H = 160, 120
PANEL, RULE, FOCUS, DANGER, CANVAS = 0x116C, 0x2AB2, 0x47BD, 0xFBAD, 0x0064
PRINTABLE = "".join(chr(c) for c in range(0x20, 0x7F))
SECRET = "S3cret-pw"  # synthetic
SEEN = []


# ---- reading a frame (the rules of experiment/candidate/test/console.py) ----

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
    out = []
    if not ops or ops[0][:5] != ("fill", 0, 0, W, H):
        return ["the frame does not start with a full clear"]
    texts = []
    for i, op in enumerate(ops):
        b = box(op)
        if not inside(b, (0, 0, W, H)):
            out.append("outside the panel: %r" % (op,))
        if op[0] == "fill":
            out += ["painted over: %r" % (t,) for t in texts if meets(box(t), b)]
            continue
        s = op[3]
        if not s or [c for c in s if not " " <= c <= "~"]:
            out.append("not printable: %r" % (s,))
        if len(s) * op[4] > 26:
            out.append("wider than 26 columns: %r" % (s,))
        out += ["overlap: %r %r" % (t[3], s) for t in texts if meets(box(t), b)]
        under = [f for f in ops[:i] if f[0] == "fill" and meets(box(f), b)][-1]
        if not inside(b, box(under)):
            out.append("across an edge: %r" % (op,))
        elif contrast(op[5], under[5]) < 4.5:
            out.append("contrast %.1f: %r" % (contrast(op[5], under[5]), op))
        texts.append(op)
    return out


def shown():
    return board._state["shown"]


def texts():
    return [o[3] for o in shown() if o[0] == "text"]


def strip(y=109):
    t = [o for o in shown() if o[0] == "text" and o[2] == y + 2]
    caps = [o for o in shown() if o[0] == "fill" and o[2] == y + 1 and o[4] == 9]
    return [(t[i][3], t[i + 1][3], caps[i // 2][5]) for i in range(0, len(t), 2)]


def field():
    """The text in the field bar, cursor excluded."""
    return "".join(o[3] for o in shown() if o[0] == "text" and o[2] == 15 and o[3] != "_")


def band(color):
    bars = [o for o in shown() if o[0] == "fill" and o[5] == color and o[1] == 0 and o[3] == W and 11 < o[2] < 109]
    return " ".join(o[3] for o in shown() if o[0] == "text" and bars and inside(box(o), box(bars[-1])))


def shot(name):
    bad = faults(shown())
    check(not bad, "%s: inside the panel, 26 columns, no overlap, readable (%r)" % (name, bad[:2]))
    SEEN.append(name)
    if SHOTS:
        for o in shown():
            if o[0] == "fill":
                print("SHOT F %d %d %d %d %d" % o[1:])
            else:
                print("SHOT T %d %d %d %d %s" % (o[1], o[2], o[4], o[5], o[3]))
        print("SHOT P " + name)


# ---- a host screen around a keyboard ----

class Host:
    """The caller's side of docs/keyboard.md: one shell screen, any number
    of keyboards over a boot, results kept for the checks."""

    def __init__(self):
        self.kb = None
        self.done = []
        self.cancelled = 0

    @property
    def repeat(self):
        """SET00's screen.repeat, forwarded from the keyboard while one is
        in front; nothing repeats once it has finished."""
        kb = self.kb
        return kb.repeat if kb is not None and kb.state in kb_states() else 0

    def draw(self, sh):
        self.kb.draw(sh)

    def key(self, sh, keys):
        self.kb.key(sh, keys)

    def on_done(self, sh, text):
        self.done.append(text)
        sh.open_launcher("")

    def on_cancel(self, sh):
        self.cancelled += 1
        sh.open_launcher("")


def kb_states():
    import zeniba_keyboard as zk
    return (zk.EDITING, zk.CONFIRM)


def held(sh, host, mask):
    """One repeated key() call as the SET00 shell makes it for a held
    button: only for a button the screen's repeat mask names, with
    sh.repeating true during the call. False if the mask refuses it."""
    if not mask & host.repeat:
        return False
    sh.repeating = True
    try:
        press(sh, mask)
    finally:
        sh.repeating = False
    return True


def start(make, **kw):
    """A fresh boot with a keyboard made by make(..., done=, cancel=) open."""
    volume(BASE)
    sh = shell()
    host = Host()
    sh.add_screen("keyboard", host)
    host.kb = make(done=host.on_done, cancel=host.on_cancel, **kw)
    sh.open_screen("keyboard")
    return sh, host


def reopen(sh, host, make, **kw):
    host.kb = make(done=host.on_done, cancel=host.on_cancel, **kw)
    sh.open_screen("keyboard")
    return host.kb


def model(kb):
    """A scratch keyboard with kb's rows, for working out paths."""
    import zeniba_keyboard as zk
    m = zk.Keyboard("m", limit=1, secret=kb.secret)
    m.hidden = kb.hidden
    return m


def path(kb, target):
    """The presses that bring kb's cursor to target (a character or an
    action name), searched over moves and the page key; None if no path."""
    import zeniba_keyboard as zk
    m = model(kb)
    want = zk.SPACE if target == " " else target
    first = (kb.page, kb.row, kb.col, kb._x)
    seen = {first: None}
    todo = [first]
    while todo:
        st = todo.pop(0)
        m.page, m.row, m.col, m._x = st
        if m.at() == want:
            out = []
            while seen[st] is not None:
                st, mask = seen[st]
                out.append(mask)
            out.reverse()
            return out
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
    p = path(kb, target)
    for mask in p:
        press(sh, mask)
    return len(p)


def type_text(sh, kb, text):
    """Types text with button presses; returns the number of presses."""
    n = 0
    for ch in text:
        n += go(sh, kb, ch) + 1
        press(sh, B)
    return n


def all_frame_texts():
    return [s for f in board._state["frames"] for s in f[2]]


# ---- cases ----

def case_layout():
    h.case("layout: every page, the field, feedback, keys and legends fit 160 x 120")
    import zeniba_keyboard as zk
    sh, host = start(zk.wifi_key)
    kb = host.kb
    shot("kb-key-empty")
    check(sh.mode == "keyboard", "the keyboard is a shell screen (%r)" % sh.mode)
    check([s[:2] for s in strip()] == [("A", "<"), ("B", "TYPE"), ("C", ">"), ("HOME", "EXIT")],
          "the key strip names A, B, C and HOME (%r)" % (strip(),))
    check("^v ROW" in texts(), "the hint names UP/DOWN (%r)" % (texts(),))
    check("0/64" in texts(), "the masthead counts characters against the limit (%r)" % (texts()[:3],))
    for want in ("abcdefghijklm", "nopqrstuvwxyz", "0123456789-_."):
        check(all(c in texts() for c in want), "the abc page shows %s" % want)
    for lab in ("Space", "Bksp", "ABC", "Show", "Done"):
        check(lab in texts(), "the action row shows %s (%r)" % (lab, texts()))
    go(sh, kb, zk.PAGE)
    check([s[1] for s in strip()][1] == "PAGE", "B's legend follows the key under the cursor (%r)" % (strip(),))
    press(sh, B)
    shot("kb-upper")
    check(all(c in texts() for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ") and "#+=" in texts(),
          "the ABC page shows the capitals and names the next page")
    press(sh, B)
    shot("kb-symbols")
    check(all(c in texts() for c in "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~") and "abc" in texts(),
          "the #+= page shows every symbol and names the next page")
    press(sh, B)
    type_text(sh, kb, "Hunter2!")
    shot("kb-key-hidden")
    check(field() == "********" and "8/63" in texts(), "a typed key shows as stars, counted (%r, %r)"
          % (field(), texts()[:3]))
    go(sh, kb, zk.SHOW)
    press(sh, B)
    shot("kb-key-shown")
    check(field() == "Hunter2!" and "Hide" in texts(), "Show reveals it and the key turns to Hide (%r)" % field())
    go(sh, kb, zk.SHOW)
    press(sh, B)
    check(field() == "********", "Hide hides it again")
    # A name longer than the field: its end and the cursor stay in view.
    long = "conference-badge-of-Ada-Lovelace"
    kb = reopen(sh, host, zk.name, value=long[:-1], limit=40)
    type_text(sh, kb, long[-1])
    shot("kb-name-long")
    check(field() == "<" + long[-24:], "the field keeps the end of a long name (%r)" % field())
    # Done while the validator refuses: dimmed, and a coral band says why.
    kb = reopen(sh, host, zk.ssid)
    sh.draw()
    done = [o for o in shown() if o[0] == "text" and o[3] == "Done"]
    check(done and done[0][5] != 0xF7BF, "Done is dim while the name is empty (%r)" % (done,))
    check("Enter the network name." in " ".join(texts()), "the validator's reason is shown (%r)" % (texts(),))
    go(sh, kb, zk.ENTER)
    press(sh, B)
    shot("kb-ssid-refused")
    check(band(DANGER) == "Enter the network name." and kb.state == zk.EDITING and not host.done,
          "Done is refused with the reason on a coral band (%r)" % band(DANGER))
    type_text(sh, kb, "lab")
    check("Ready: Done accepts." in texts(), "a valid name says Done accepts it (%r)" % (texts(),))
    shot("kb-ssid-ready")
    kb = reopen(sh, host, zk.wifi_key, value="p" * 62)
    type_text(sh, kb, "qx")
    shot("kb-key-limit")
    check(band(DANGER) == "Limit: 63 characters." and len(kb) == 63, "the limit is said on a band (%r)"
          % band(DANGER))
    press(sh, HOME)
    shot("kb-discard")
    check(texts()[0] == "Discard?" and [o for o in shown() if o[0] == "fill" and o[5] == DANGER and o[2] == 0],
          "the discard confirmation has a coral masthead (%r)" % (texts()[:1],))
    check([s[:2] for s in strip()] == [("A", "KEEP"), ("B", "DISCARD"), ("C", "KEEP")]
          and strip()[1][2] == DANGER, "B DISCARD is the coral cap; A and C keep (%r)" % (strip(),))
    check("Leave Wi-Fi key and" in texts() and "63 characters. Nothing is" in texts(),
          "the confirmation names the field and the length, not the text (%r)" % (texts(),))
    h.down()


def case_navigation():
    h.case("navigation: rows and columns wrap; a vertical move keeps its column")
    import zeniba_keyboard as zk
    sh, host = start(zk.wifi_key)
    kb = host.kb
    check(kb.at() == "a", "the cursor starts on a (%r)" % kb.at())
    press(sh, UP)
    check(kb.row == 3, "UP from the top row wraps to the action row (%r)" % kb.row)
    press(sh, DOWN)
    check(kb.at() == "a", "DOWN from the action row wraps to the top row (%r)" % kb.at())
    press(sh, A)
    check(kb.at() == "m", "A from the first key wraps to the last (%r)" % kb.at())
    press(sh, C)
    check(kb.at() == "a", "C from the last key wraps to the first (%r)" % kb.at())
    # The repeat mask is navigation only, and the wrapper forwards it.
    check(zk.Keyboard.repeat == UP | DOWN | A | C == 0x17 and host.repeat == zk.Keyboard.repeat,
          "the repeat mask is exactly UP|DOWN|A|C and the wrapper forwards it (%#x, %#x)"
          % (zk.Keyboard.repeat, host.repeat))
    check(not held(sh, host, B) and not held(sh, host, HOME), "B and HOME do not repeat")
    # Held navigation: one press, then repeats. Thirteen steps right go
    # once round the row, four down once round the rows.
    press(sh, C)
    for _ in range(12):
        held(sh, host, C)
    check(kb.at() == "a", "a held C going 13 steps once round the row wraps (%r)" % kb.at())
    press(sh, DOWN)
    for _ in range(3):
        held(sh, host, DOWN)
    check(kb.at() == "a", "a held DOWN going 4 steps once round the rows wraps (%r)" % kb.at())
    press(sh, A)
    for _ in range(3):
        press(sh, DOWN)
    check(kb.at() == zk.ENTER, "under m is Done (%r)" % kb.at())
    press(sh, DOWN)
    check(kb.at() == "m", "DOWN through the action row returns to its column (%r)" % kb.at())
    # One event with several bits: UP, DOWN, A and C in that order, then B.
    press(sh, UP | C)
    check(kb.row == 3 and kb.at() == zk.SPACE, "UP|C moves up and then right (%r)" % kb.at())
    press(sh, DOWN | B)
    check(kb.row == 0 and kb._text() == kb.at(), "DOWN|B moves and then types (%d typed)" % len(kb))
    # B does not repeat: each Bksp is its own press.
    press(sh, UP)
    for _ in range(3):
        type_text(sh, kb, "z")
    go(sh, kb, zk.BKSP)
    for _ in range(9):
        press(sh, B)
    check(len(kb) == 0 and kb.state == zk.EDITING,
          "separate B presses on Bksp delete to empty and stop (%d)" % len(kb))
    h.down()


def case_reachability():
    h.case("reachability: every printable character can be typed from the start")
    import zeniba_keyboard as zk
    kb = zk.Keyboard("All", limit=len(PRINTABLE))
    worst, unreachable = 0, []
    for ch in PRINTABLE:
        p = path(kb, ch)
        if p is None:
            unreachable.append(ch)
        else:
            worst = max(worst, len(p))
    check(not unreachable, "every printable character has a key (missing %r)" % (unreachable,))
    for act in (zk.SPACE, zk.BKSP, zk.PAGE, zk.ENTER):
        check(path(kb, act) is not None, "the %s key can be reached" % act)
    check(path(zk.wifi_key(), zk.SHOW) is not None, "the Show key of a secret can be reached")
    check(worst <= 12, "no character is more than 12 presses from the start (%d)" % worst)
    sh, host = start(zk.Keyboard, title="All", limit=len(PRINTABLE))
    n = type_text(sh, host.kb, PRINTABLE)
    go(sh, host.kb, zk.ENTER)
    press(sh, B)
    check(host.done == [PRINTABLE], "all %d printable characters typed in order with %d presses (%r)"
          % (len(PRINTABLE), n, host.done[:1]))
    print("presses for all printable ASCII: %d; worst single character from the start: %d" % (n, worst))
    h.down()


def case_validation():
    h.case("validation: WPA2 and SSID rules agree with zeniba_wifi; limits and Done")
    import zeniba_keyboard as zk
    import zeniba_wifi as zw
    keys = ["", "a", "1234567", "12345678", "p" * 63, "p" * 64, "a" * 64, "A1" * 32, "g" * 64, "a" * 65,
            "a" * 63 + "g", "with space ok", "tab\there1", "café-café"]
    bad = [k for k in keys if (zk.wpa2_problem(k) is None) != zw.valid_key(k)]
    check(not bad, "the WPA2 rule agrees with zeniba_wifi.valid_key (%d disagree)" % len(bad))
    names = ["", "a", "x" * 32, "x" * 33, "lab net", "ctl\x01", "\x7f"]
    bad = [s for s in names if (zk.ssid_problem(s) is None) != zw.valid_ssid(s)]
    check(not bad, "the SSID rule agrees with zeniba_wifi.valid_ssid (%d disagree)" % len(bad))
    check([zk.wpa2_limit(s) for s in ("", "ab12", "ab1g")] == [64, 64, 63], "64 only while all hex")

    sh, host = start(zk.wifi_key)
    kb = host.kb
    type_text(sh, kb, "1234567")
    go(sh, kb, zk.ENTER)
    press(sh, B)
    check(band(DANGER) == "At least 8 characters: 1 more." and not host.done,
          "a 7 character key is refused (%r)" % band(DANGER))
    type_text(sh, kb, "8")
    go(sh, kb, zk.ENTER)
    press(sh, B)
    check(host.done == ["12345678"] and sh.mode == "launcher", "an 8 character key is accepted (%d)" % len(host.done))

    kb = reopen(sh, host, zk.wifi_key, value="p" * 62)
    type_text(sh, kb, "q")
    type_text(sh, kb, "r")
    check(len(kb) == 63 and band(DANGER) == "Limit: 63 characters.",
          "a 64th character that is not hex is refused (%d)" % len(kb))
    kb = reopen(sh, host, zk.wifi_key, value="a" * 63)
    check("63/64" in texts(), "63 hex digits count against 64 (%r)" % (texts()[:3],))
    type_text(sh, kb, "g")
    check(len(kb) == 63 and band(DANGER) == "Limit: 63 characters.",
          "a 64th character that is not hex is refused after hex digits, at the 63 limit (%d, %r)"
          % (len(kb), band(DANGER)))
    type_text(sh, kb, "F")
    check(len(kb) == 64 and "64/64" in texts(), "a 64th hex digit is accepted")
    type_text(sh, kb, "0")
    check(len(kb) == 64 and band(DANGER) == "Limit: 64 characters.", "a 65th character is refused")
    go(sh, kb, zk.ENTER)
    press(sh, B)
    check(host.done[-1] == "a" * 63 + "F", "64 hex digits are accepted by Done")
    kb = reopen(sh, host, zk.wifi_key)
    go(sh, kb, zk.ENTER)
    press(sh, B)
    check(host.done[-1] == "", "an empty key is accepted: an open network")

    kb = reopen(sh, host, zk.ssid, value="n" * 32)
    type_text(sh, kb, "x")
    check(len(kb) == 32 and band(DANGER) == "Limit: 32 characters.", "a 33rd SSID character is refused")
    kb = reopen(sh, host, zk.name)
    type_text(sh, kb, "  ")
    go(sh, kb, zk.ENTER)
    press(sh, B)
    check(band(DANGER) == "Enter a name." and len(host.done) == 3, "a blank name is refused")

    for value, limit in ((SECRET + "\n", 32), ("x" * 9, 8), ("café", 8)):
        try:
            zk.Keyboard("t", value, limit=limit)
            msg = None
        except ValueError as e:
            msg = str(e)
        check(msg is not None and value not in msg and "caf" not in msg,
              "a start value the keyboard cannot hold is refused without quoting it (%r)" % msg)
    for value in ("g" * 64, "a" * 63 + "g"):
        try:
            zk.wifi_key(value=value)
            msg = None
        except ValueError as e:
            msg = str(e)
        check(msg is not None and value not in msg,
              "a start key over its own limit is refused without quoting it (%r)" % msg)
    check(len(zk.wifi_key(value="a" * 64)) == 64, "a start key of 64 hex digits is taken")
    h.down()


def case_redaction():
    h.case("redaction: a hidden key is never drawn, logged or shown by repr")
    import zeniba_keyboard as zk
    sh, host = start(zk.wifi_key)
    kb = host.kb
    check(kb.hidden, "a key starts hidden")
    f0 = len(board._state["frames"])
    type_text(sh, kb, SECRET)
    leaked = [s for f in board._state["frames"][f0:] for s in f[2]
              if any(SECRET[i:i + 3] in s for i in range(len(SECRET) - 2))]
    check(not leaked, "no frame while typing draws any part of the hidden key (%r)" % leaked[:1])
    check(field() == "*" * len(SECRET), "the field is one star per character (%r)" % field())
    check(SECRET not in repr(kb) and repr(kb).startswith("<Keyboard Wi-Fi key 9/64"),
          "repr shows the title and the length, not the key (%r)" % repr(kb))
    go(sh, kb, zk.ENTER)
    press(sh, B)
    check(host.done == [SECRET], "Done hands the key to the caller")
    check(kb.state == zk.DONE and len(kb) == 0 and not any(kb._buf), "Done leaves the buffer zeroed")
    logs = [s for s in sh.logged.lines if SECRET in s] + [e for e in sh.events if SECRET in repr(e)]
    check(not logs, "the shell's log and events hold no part of the key (%r)" % logs[:1])
    shown_once = [s for s in all_frame_texts() if SECRET in s]
    check(not shown_once, "no frame ever drew the key (%r)" % shown_once[:1])
    h.down()


def case_cancel():
    h.case("cancellation: HOME asks before discarding typed text; discard zeroes it")
    import zeniba_keyboard as zk
    sh, host = start(zk.ssid)
    press(sh, HOME)
    check(host.cancelled == 1 and host.kb.state == zk.CANCELLED and sh.mode == "launcher",
          "HOME with nothing typed cancels at once")
    kb = reopen(sh, host, zk.wifi_key)
    type_text(sh, kb, "ab")
    press(sh, HOME)
    check(kb.state == zk.CONFIRM and host.cancelled == 1, "HOME after typing asks before discarding (%r)" % kb.state)
    for keep in (A, C, UP, DOWN, HOME):
        press(sh, keep)
        check(kb.state == zk.EDITING and len(kb) == 2, "mask %#x keeps the text" % keep)
        press(sh, HOME)
    # A button held into the confirmation repeats there; a repeat must not
    # answer it.
    for nav in (A, C, UP, DOWN):
        held(sh, host, nav)
        check(kb.state == zk.CONFIRM and len(kb) == 2, "a repeated %#x leaves the confirmation open" % nav)
    press(sh, B)
    check(kb.state == zk.CANCELLED and host.cancelled == 2 and not host.done,
          "B on the confirmation discards and cancels once")
    check(host.repeat == 0, "nothing repeats once the keyboard has finished (%#x)" % host.repeat)
    check(len(kb) == 0 and not any(kb._buf), "discard leaves the buffer zeroed")
    for mask in (B, HOME, A):
        press(sh, mask)
    check(host.cancelled == 2 and not host.done and kb.state == zk.CANCELLED,
          "presses after the end reach nothing")
    # A started text counts as typed only once edited.
    kb = reopen(sh, host, zk.ssid, value="lab")
    press(sh, HOME)
    check(host.cancelled == 3 and kb.state == zk.CANCELLED, "HOME on an unedited start value cancels at once")
    h.down()


case_layout()
case_navigation()
case_reachability()
case_validation()
case_redaction()
case_cancel()
check(len(SEEN) == len(set(SEEN)), "every shot has its own name")
h.finish("keyboard")

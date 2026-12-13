# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS SET08: the Profile page of Settings (docs/profile.md).
# zeniba_prefs has the shell attach this module on an ordinary boot, at
# order 50. Recovery and USB disk mode never run it.
#
#   Name, Org, Contact, Device   short printable text, typed with the SET02
#                 keyboard. A edits, B twice clears. Nothing here sends any
#                 of it anywhere: the device name is not a network
#                 hostname and no field reaches the network service.
#   Apps          off by default. On (after a screen that says what apps
#                 get and that a trusted app may keep a copy), each running
#                 app gets a read-only snapshot as "zeniba_wearer" in its
#                 own module cache, then EV_WEARER. Off and reset() revoke
#                 the snapshots at once.
#
# The fields are the "profile" section of /zeniba/device.json
# (zeniba_device.Section). Nothing here logs, raises with or reports the
# text of a field: log lines name the field and its length only.
import zeniba_device
import zeniba_keyboard as zk
import zeniba_prefs as zp
import zeniba_ui as ui

ORDER = 50  # the page's place in Settings
MODE = "profile"
MODE_KB = "profilekb"
MODE_SHARE = "profileshare"

# (key, row label, keyboard title, limit). Short keys keep the shared file
# small; the limits keep a worst case (every character escaped) near 250 B.
FIELDS = (("n", "Name", "Name", 24), ("o", "Org", "Organization", 24), ("c", "Contact", "Contact", 40),
          ("d", "Device", "Device name", 16))
# What an app asks zeniba_wearer.get() for, in FIELDS order.
NAMES = ("name", "org", "contact", "device")

FG, WK = 0, 1
GUEST = "zeniba_wearer"  # the module name apps import
EV_WEARER = 0x4220  # posted after a hand-over, a change and a revocation
LIVE = (2, 3)  # PHASE_RUNNING, PHASE_HELD
FULL = -5

A = 0x10
B = 0x08
C = 0x04
UP = 0x02
DOWN = 0x01
HOME = 0x20


def _text_ok(limit):
    def ok(v):
        return type(v) is str and len(v) <= limit and (not v or (" " <= min(v) and max(v) <= "~"))
    return ok


PREFS = zeniba_device.Section("profile", dict([(f[0], ("", _text_ok(f[3]))) for f in FIELDS] +
                                              [("s", (False, (True, False)))]))


def save(sh, **changes):
    """(good, message). Logs which fields changed and their lengths, never
    their text. On a failure nothing changed, in the file or in use."""
    try:
        written = PREFS.save(**changes)
    except (OSError, ValueError, MemoryError) as e:
        sh.log("profile not saved: %r" % (e,))
        return False, "Not saved: %r" % (e,)
    if not written:
        return True, "Unchanged; nothing written."
    sh.log("profile saved: " + ", ".join(k + ("=%r" % v if k == "s" else " (%d chars)" % len(v))
                                         for k, v in sorted(changes.items())))
    VER[0] += 1
    return True, "Saved."


# ---- what apps see ----

# Compiled once per hand-over into a dict of its own: the methods' globals
# hold this app's cell and nothing of the system, and a change an app makes
# to its class or globals reaches no other app.
SRC = """class Wearer:
    EV_WEARER = %d
    def shared(self):
        return _c[0] is not None
    def get(self, field):
        d = _c[0]
        return "" if d is None else d.get(field, "")
    def profile(self):
        d = _c[0]
        return {} if d is None else dict(d)
w = Wearer()
""" % EV_WEARER

VER = [0]  # bumped by every change, so running apps get a new snapshot
HAND = [None, None]  # per slot: [generation, cell or None, VER handed]


def snapshot():
    """A new dict of the four fields, or None while apps may not see them."""
    if not PREFS.get("s"):
        return None
    return dict((n, PREFS.get(f[0])) for n, f in zip(NAMES, FIELDS))


def facade(cell):
    g = {"_c": cell}
    exec(SRC, g)
    return g["w"]


def revoke():
    """Empties every snapshot handed out, now. Apps learn of it by EV_WEARER
    with 0 on the next step."""
    for st in HAND:
        if st is not None and st[1] is not None:
            st[1][0] = None
    VER[0] += 1


def hand_over(sh):
    """The step hook. Each live generation of either slot gets a facade the
    first time the wearer shares; later changes replace the snapshot inside
    it. One store into the slot's module cache per generation: a worker
    running on core 1 sees a single new entry (as U04's zeniba_net), and a
    refresh is one list item."""
    for slot in (FG, WK):
        p = sh.procs[slot]
        if p is None or not sh.runtime:
            HAND[slot] = None
            continue
        if sh.z.occupant(slot) != p.gen or sh.z.phase(slot) not in LIVE:
            continue
        st = HAND[slot]
        if st is not None and st[0] == p.gen and st[2] == VER[0]:
            continue
        if st is None or st[0] != p.gen:
            st = HAND[slot] = [p.gen, None, -1]
        data = snapshot()
        if st[1] is None:
            if data is None:
                st[2] = VER[0]
                continue
            mods = sh.z.modules(slot)
            if mods is None:
                continue
            st[1] = [data]
            mods[GUEST] = facade(st[1])
            sh.log("profile: %s handed to slot %d generation %d" % (GUEST, slot, p.gen))
        else:
            st[1][0] = data
        rc = sh.z.post(slot, p.gen, EV_WEARER, 0 if data is None else 1)
        if rc != FULL:  # a full queue: post again on the next step
            st[2] = VER[0]


def stop_sharing(sh):
    """Off in the file and, even if that save fails, in use until the next
    boot: the snapshots are revoked either way."""
    good, message = save(sh, s=False)
    PREFS.values["s"] = False
    revoke()
    return good, "Apps no longer get it." if good else message + " Off until restart."


# ---- screens ----

def _value(i):
    return PREFS.get(FIELDS[i][0])


class Page:
    """Four fields and the app sharing switch."""

    repeat = UP | DOWN

    def __init__(self):
        self.sel = 0
        self.armed = False  # B pressed once on a set field: B again clears
        self.message = ""
        self.good = False

    def open(self, sh, message="", good=False):
        self.armed = False
        self.message, self.good = message, good
        sh.open_screen(MODE)

    def draw(self, sh):
        ui.screen(sh, "PROFILE", ui.position(self.sel, 5))
        ui.status(sh, "Local profile", "apps " + ("on" if PREFS.get("s") else "off"))
        for i, f in enumerate(FIELDS):
            v = _value(i)
            ui.row(sh, ui.BODY_Y + i * ui.ROW, f[1], ui.clip(v, ui.COLS - 2 - len(f[1])) if v else "-",
                   i == self.sel)
        ui.row(sh, ui.BODY_Y + 4 * ui.ROW, "Share with apps", "On" if PREFS.get("s") else "Off", self.sel == 4)
        ui.message(sh, self.message, self.good)
        if self.sel < 4:
            v = _value(self.sel)
            if v:
                ui.name(sh, ui.DETAIL_Y, v, ui.TEXT)
            else:
                ui.paragraph(sh, ui.DETAIL_Y, "Not set. A types it." if self.sel < 3
                             else "Not set. Stays on this badge.")
            ui.keys(sh, (("A", "EDIT"), ("B", "CLEAR", bool(v)), ("C", "BACK")), danger="B" if self.armed else None)
        else:
            ui.paragraph(sh, ui.DETAIL_Y, "Apps you run can read it." if PREFS.get("s")
                         else "Off: apps get nothing.")
            ui.keys(sh, (("A", "SWITCH"), ("C", "BACK")))
        sh.present()

    def key(self, sh, keys):
        armed, self.armed = self.armed, False
        if keys & HOME:
            return sh.open_launcher("")
        if keys & C:
            return zp.back(sh)
        if keys & (UP | DOWN):
            self.sel = (self.sel + (1 if keys & DOWN else -1)) % 5
            self.message = ""
        elif keys & A:
            if self.sel == 4:
                if PREFS.get("s"):
                    self.good, self.message = stop_sharing(sh)
                else:
                    sh.open_screen(MODE_SHARE)
            else:
                KEYS.open(sh, self.sel)
        elif keys & B and self.sel < 4 and _value(self.sel):
            if not armed:
                self.armed = True
                self.good, self.message = False, "B again clears %s." % FIELDS[self.sel][1]
            else:
                self.good, self.message = save(sh, **{FIELDS[self.sel][0]: ""})
                if self.good:
                    self.message = FIELDS[self.sel][1] + " cleared."


class Keys:
    """The SET02 keyboard for one field. Done saves, HOME (and Discard)
    keeps the saved text."""

    def __init__(self):
        self.kb = None
        self.field = 0

    @property
    def repeat(self):
        kb = self.kb
        return kb.repeat if kb is not None and kb.state in (zk.EDITING, zk.CONFIRM) else 0

    def open(self, sh, i):
        if self.kb is not None:
            self.kb.wipe()
        f = FIELDS[i]
        self.field = i
        self.kb = zk.Keyboard(f[2], _value(i), limit=f[3], done=self.done, cancel=self.cancel)
        sh.open_screen(MODE_KB)

    def done(self, sh, text):
        self.kb = None
        good, message = save(sh, **{FIELDS[self.field][0]: text.strip()})
        PAGE.open(sh, message, good)

    def cancel(self, sh):
        self.kb = None
        PAGE.open(sh, "Kept.", True)

    def draw(self, sh):
        self.kb.draw(sh)

    def key(self, sh, keys):
        self.kb.key(sh, keys)


class Share:
    """What turning sharing on means. Only a fresh A turns it on."""

    def draw(self, sh):
        ui.screen(sh, "SHARE WITH APPS?", rail=ui.KEY)
        y = ui.paragraph(sh, ui.BODY_Y, "Apps you run can then read your name, org, contact and device name.",
                         ui.TEXT, rows=4)
        ui.paragraph(sh, y + 4, "An app may keep a copy after you turn this off. Share only with apps you trust.",
                     rows=4)
        ui.keys(sh, (("A", "SHARE"), ("B", "KEEP OFF")))
        sh.present()

    def key(self, sh, keys):
        if keys & HOME:
            return sh.open_launcher("")
        if keys != A or sh.repeating:
            return PAGE.open(sh, "Still off.", True)
        good, message = save(sh, s=True)
        PAGE.open(sh, "Shared with apps." if good else message, good)


# ---- the API for later tasks (SET10) ----

def reset(sh):
    """Profile defaults: every field empty and app sharing off. Removes the
    "profile" section and empties every snapshot handed to apps. Raises
    OSError or ValueError like zeniba_device.Section.reset(); the
    snapshots are revoked and sharing is off until the next boot even
    then."""
    try:
        PREFS.reset()
    finally:
        PREFS.values["s"] = False
        revoke()
    sh.log("profile reset")


PAGE = Page()
KEYS = Keys()
SHARE = Share()


def _open(sh, keys):
    PAGE.sel = 0
    PAGE.open(sh)


def _detail(sh):
    return "%d of 4 set, apps %s" % (len([1 for i in range(4) if _value(i)]), "on" if PREFS.get("s") else "off")


def attach(sh):
    PREFS.load()
    HAND[0] = HAND[1] = None
    sh.log("profile %s (%s)" % (_detail(sh), PREFS.reason or "saved"))
    sh.add_screen(MODE, PAGE)
    sh.add_screen(MODE_KB, KEYS)
    sh.add_screen(MODE_SHARE, SHARE)
    zp.add_page(sh, ORDER, "Profile", _open, _detail)
    sh.on("step", lambda: hand_over(sh))

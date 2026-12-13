# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS SET06: the Wi-Fi page of Settings (docs/wifi-settings.md).
# zeniba_prefs has the shell attach this module on an ordinary boot; it adds
# the page at order 10 and the screens behind it. Recovery, a gesture boot
# and USB disk mode never run it.
#
#   Wi-Fi         what the badge is on now and what is saved as the choice,
#                 signal and address, the saved networks (at most four),
#                 Join a network, Hidden network, Reconnect and Wi-Fi off.
#   Join          a scan on demand (zeniba_wifiscan), strongest first, then
#                 Join once or Join & save, the password on the SET02
#                 keyboard, and the SET03 trial join (zeniba_wifi).
#   A network     Connect or Reconnect, Change password, Forget.
#
# Rules the code keeps:
#   * A scan runs only while the scan screen shows. Any other screen, a
#     press that leaves, an exception, a takeover by another screen, Sleep
#     or USB disk mode cancels it on the same loop pass, so no scan session
#     outlives the screen and the radio goes back to how the scan found it.
#   * A keyboard lives only while its screen shows. Leaving it any way but
#     Done wipes its buffer. A typed password is kept only until the join
#     starts or the flow ends, never drawn, logged or put in an event.
#   * Join & save writes nothing before the new network has an address
#     (join_network(save=True)). A full list asks which network to replace,
#     and a malformed file asks before it is replaced, both before typing.
#   * Before the badge leaves a network or ends transfers, the wearer
#     confirms what will end, and that is checked again on A.
#   * Nothing falls back to another network by itself. After a failure the
#     page offers the earlier saved network, and only A joins it.
#   * A network is joined by its exact name. A scanned name that is not
#     UTF-8, or holds control characters, cannot be joined and says why.
#   * Logs never hold an SSID or a key.
#
# Everything runs on the shell's loop between run() calls; nothing waits.
import zeniba_keyboard as zk
import zeniba_prefs
import zeniba_shell
import zeniba_ui as ui
import zeniba_wifiscan as ws

ORDER = 10  # the page's place in Settings
M_PAGE = "wifi"
M_SCAN = "wifiscan"
M_NET = "wifinet"
M_PICK = "wifipick"
M_ASK = "wifiask"
M_KB = "wifikb"
M_JOIN = "wifijoin"
M_PROF = "wifiprof"
MODES = (M_PAGE, M_SCAN, M_NET, M_PICK, M_ASK, M_KB, M_JOIN, M_PROF)

SCAN_MS = 8000  # the helper's default; the vendor scan uses 10 s
RETRY_MS = 500  # while an abandoned scan drains (docs/wifi-scan.md)
WAIT_MS = 34000  # the 32 s drain and a little more, then give up
MAX_SAVED = 4

A = 0x10
B = 0x08
C = 0x04
UP = 0x02
DOWN = 0x01
HOME = 0x20

_diff = zeniba_shell.time.ticks_diff


def _ticks():
    return zeniba_shell._ticks()  # the shell's clock, which fixtures replace


def show(ssid):
    """A saved or typed name as the scan shows it: printable ASCII, every
    other byte as a \\xNN escape, so two names never look alike."""
    return ws.display_name(ssid.encode())


def _utf8(b):
    """True for well-formed UTF-8: no overlong form, no surrogate, nothing
    above U+10FFFF, no cut sequence."""
    i, n = 0, len(b)
    while i < n:
        c = b[i]
        if c < 0x80:
            i += 1
            continue
        if 0xC2 <= c <= 0xDF:
            k, lo, hi = 1, 0x80, 0xBF
        elif c == 0xE0:
            k, lo, hi = 2, 0xA0, 0xBF
        elif c == 0xED:
            k, lo, hi = 2, 0x80, 0x9F
        elif 0xE1 <= c <= 0xEF:
            k, lo, hi = 2, 0x80, 0xBF
        elif c == 0xF0:
            k, lo, hi = 3, 0x90, 0xBF
        elif 0xF1 <= c <= 0xF3:
            k, lo, hi = 3, 0x80, 0xBF
        elif c == 0xF4:
            k, lo, hi = 3, 0x80, 0x8F
        else:
            return False
        if i + k >= n or not lo <= b[i + 1] <= hi:
            return False
        for j in range(i + 2, i + k + 1):
            if not 0x80 <= b[j] <= 0xBF:
                return False
        i += k + 1
    return True


def joinable(ssid):
    """(name, "") with the str zeniba_wifi joins for scanned SSID bytes, or
    (None, why). The str must encode back to exactly these bytes."""
    if not 0 < len(ssid) <= zk.SSID_MAX:
        return None, "The name is not 1 to 32 bytes."
    if not _utf8(ssid):
        return None, "The name is not UTF-8 text. It cannot be joined."
    for c in ssid:
        if c < 0x20 or c == 0x7F:
            return None, "The name holds control characters. It cannot be joined."
    try:
        s = ssid.decode()  # MicroPython refuses a cut sequence, not an overlong one
    except Exception:  # noqa: BLE001 - UnicodeError
        s = None
    if s is None or s.encode() != ssid:
        return None, "The name cannot be joined exactly."
    return s, ""


def _status(sh):
    w = sh.wifi
    if w is None:
        return None
    try:
        return w.status()
    except Exception as e:  # noqa: BLE001 - the page still draws
        sh.log("wifi status raised %s" % type(e).__name__)
        return None


def _saved(sh):
    """(names, summary) of the saved networks, from the last load or save."""
    w = sh.wifi
    if w is None:
        return [], None
    summ = w.current()
    return [n["ssid"] for n in summ["networks"]], summ


def saved_as(sh, net):
    """True when a scanned network is saved: the same name and security."""
    _names, summ = _saved(sh)
    for n in summ["networks"] if summ else ():
        if n["ssid"].encode() == net.ssid and n["secured"] == net.secured:
            return True
    return False


def _err(e):
    """A failure as wearer text. ValueError text from zeniba_wifi names a
    rule and never a value."""
    if isinstance(e, OSError):
        no = e.args[0] if e.args else 0
        if no == 19:
            return "The app volume is in use or missing."
        return "Storage error %s." % no
    if isinstance(e, ValueError) or getattr(e, "state", None) is not None:
        return str(e)  # ValueError and WifiError: a rule or a redacted reason
    return type(e).__name__


def impact(sh, st=None):
    """(text, snapshot) of what a change of network ends now, or (None,
    None) when nothing would."""
    st = st if st is not None else _status(sh)
    if st is None:
        return None, None
    link, n = st["link"], st["transfers"]
    live = st["ssid"] if link == "up" else st["target"]
    parts = []
    if link == "up" and live is not None:
        parts.append("Leaves %s." % show(live))
    elif link in ("joining", "lost", "failed") and live is not None:
        parts.append("Stops joining %s." % show(live))
    if n:
        parts.append("%d transfer%s will end." % (n, "" if n == 1 else "s"))
    if not parts:
        return None, None
    return " ".join(parts), (link, live, n)


def changed(old, new):
    """True when new would end something the wearer was not shown."""
    if new is None:
        return False
    return old is None or new[0] != old[0] or new[1] != old[1] or new[2] > old[2]


# ---- what the wearer is doing ----

class Flow:
    """One join, from the choice of network to the join: the network, how
    to join and the typed key. Dropped on every exit."""

    def __init__(self, ssid=None, secured=None, origin=M_PAGE):
        self.ssid = ssid  # the exact str to join
        self.secured = secured  # None until chosen (hidden network)
        self.origin = origin  # where C goes back to
        self.typed = False  # the name was typed: C goes back to the security
        self.save = None  # None until chosen
        self.reset()
        self.prev = None  # the saved choice before the join

    def reset(self):
        """Back to the choice of Join once or Join & save."""
        self.save = None
        self.replace = None
        self.discard = False
        self.malformed = ""
        self.full = False
        self.checked = False
        self.key = None

    def __repr__(self):
        return "<Flow %s save=%r>" % ("key" if self.key else "nokey", self.save)


FLOW = [None]


def drop_flow():
    f = FLOW[0]
    if f is not None:
        f.key = None
    FLOW[0] = None


def next_step(sh):
    """Opens the next screen the flow needs, or starts the join."""
    f = FLOW[0]
    if f is None:
        return PAGE.open(sh)
    if f.secured is None:
        return NET.open(sh, "security")
    if f.save is None:
        return NET.open(sh, "mode")
    if f.save:
        if not f.checked:
            why = check_storage(sh, f)
            if why:
                f.reset()
                return NET.open(sh, "mode", why)
        if f.malformed and not f.discard:
            return ASK.malformed(sh)
        if f.full and f.replace is None:
            return PICK.open(sh)
    if f.secured and f.key is None:
        return KB.password(sh)
    return confirm_then(sh, "JOIN?", "Join %s." % show(f.ssid), start_join, back_to_net)


def check_storage(sh, f):
    """Reads the file again before Join & save. Returns why it cannot be
    saved, or "" with f.malformed and f.full set."""
    summ = sh.wifi.load()
    st = summ["state"]
    if st in ("unavailable", "unreadable"):
        return "Cannot save now: saved settings %s. Join once works." % st
    f.malformed = summ["reason"] if st == "malformed" else ""
    names = [n["ssid"] for n in summ["networks"]]
    f.full = not f.malformed and f.ssid not in names and len(names) >= MAX_SAVED
    f.checked = True
    return ""


def back_to_net(sh):
    f = FLOW[0]
    if f is None:
        return PAGE.open(sh)
    f.reset()
    NET.open(sh, "mode")


def start_join(sh):
    f = FLOW[0]
    w = sh.wifi
    st = _status(sh)
    f.prev = st["selected"] if st else None
    key = f.key or ""
    try:
        t = w.join_network(f.ssid, key, save=bool(f.save), replace=f.replace, discard_malformed=f.discard)
    except w.FullError:
        f.full, f.replace = True, None
        return PICK.open(sh, "The list filled up. Choose again.")
    except w.MalformedError:
        f.malformed, f.discard = "the file changed", False
        return ASK.malformed(sh)
    except w.WifiError:
        f.key = None
        return NET.open(sh, "mode", "The network service is off. Restart the badge to join.")
    except (ValueError, OSError) as e:
        f.key = None
        return NET.open(sh, "mode", "Not joined: " + _err(e))
    f.key = None
    sh.log("wifi join started (%s)" % ("save" if f.save else "once"))
    JOIN.trial(sh, t["n"], f)


def rejoin(sh, prev):
    """Joins the earlier saved network again, on the wearer's A."""
    w = sh.wifi
    names, summ = _saved(sh)
    if prev not in names:
        return JOIN.say(sh, "%s is no longer saved." % show(prev))
    try:
        if summ["selected"] != prev:
            w.select(prev)
        w.reconnect()
    except Exception as e:  # noqa: BLE001 - WifiError, OSError, ValueError
        return JOIN.say(sh, "Not rejoined: " + _err(e))
    sh.log("wifi rejoin of the saved network")
    JOIN.saved(sh, prev, None)


def connect(sh, ssid):
    """A saved network: select it and apply, as a boot would."""
    w = sh.wifi
    st = _status(sh)
    prev = st["selected"] if st else None
    try:
        if prev != ssid:
            w.select(ssid)
        w.reconnect()
    except Exception as e:  # noqa: BLE001
        return PROF.open(sh, ssid, "Not connected: " + _err(e))
    sh.log("wifi connect to a saved network")
    JOIN.saved(sh, ssid, prev)


def secured_saved(sh, ssid):
    """True or False: how ssid is saved; None when it is not saved."""
    _names, summ = _saved(sh)
    for n in summ["networks"] if summ else ():
        if n["ssid"] == ssid:
            return bool(n["secured"])
    return None


def resync(scr, rows):
    """For a key on a list that may have changed since it was drawn: True
    when the rows are still the ones drawn. Otherwise the selection moves
    to the row it was on (or stays in range), the screen is redrawn and the
    key must do nothing."""
    sig = [(r[0], r[-1]) for r in rows]
    if sig == scr.drawn:
        return True
    old = scr.drawn[scr.sel] if 0 <= scr.sel < len(scr.drawn) else None
    scr.sel = sig.index(old) if old in sig else min(scr.sel, len(rows) - 1)
    scr.drawn = sig
    scr.message, scr.good = "The list changed. Check and press A again.", False
    return False


def watch(scr, sh):
    """From the step hook: redraw when the rows changed since the last
    frame, such as a link going down or a file edited over USB."""
    if [(r[0], r[-1]) for r in scr.rows(sh)] != scr.drawn:
        sh.dirty = True


def confirm_then(sh, title, lead, action, back):
    """Runs action(sh) now when no network or transfer would end;
    otherwise asks first and checks again on A."""
    if impact(sh)[0] is None:
        return action(sh)
    ASK.open(sh, title, lead, action, back)


# ---- the page ----

class Page:
    """Status, the saved networks and what to do."""

    repeat = UP | DOWN

    def __init__(self):
        self.sel = 0
        self.top = 0
        self.message = ""
        self.good = False
        self.drawn = []  # (kind, arg) of the rows on the panel

    def open(self, sh, message="", good=False, sel=None):
        drop_flow()
        self.message, self.good = message, good
        if sel is not None:
            self.sel = sel
        sh.open_screen(M_PAGE)

    def rows(self, sh):
        """(kind, label, right, detail, arg)"""
        st = _status(sh)
        names, summ = _saved(sh)
        out = [("status", "Status", st["link"] if st else "none", self.status_detail(st), None)]
        if summ is not None and summ["state"] not in ("ok", "absent"):
            out.append(("bad", "Saved file " + summ["state"], "", summ["reason"] or summ["state"], None))
        live = st["ssid"] if st else None
        sel = summ["selected"] if summ else None
        for n in summ["networks"] if summ else ():
            s = n["ssid"]
            tag = "on" if s == live else ("sel" if s == sel else "")
            what = ("Secured" if n["secured"] else "Open") + (", in use" if s == live else "")
            what += ", saved choice" if s == sel else ""
            out.append(("net", show(s), tag, what + ".", s))
        out.append(("scan", "Join a network", "", "Scans for 2.4 GHz networks nearby.", None))
        out.append(("hidden", "Hidden network", "", "Type a name that the scan cannot show.", None))
        if sel is not None:
            out.append(("again", "Reconnect", "", "Joins the saved choice %s again." % show(sel), sel))
        if sel is not None or (st and st["link"] != "off"):
            out.append(("off", "Wi-Fi off", "", "Disconnects and stays off. Saved networks stay.", None))
        return out

    @staticmethod
    def status_detail(st):
        if st is None:
            return "No Wi-Fi settings module."
        sel = "Saved choice: " + (show(st["selected"]) if st["selected"] is not None else "none")
        if st["link"] == "up":
            ip = st["ip"] or "no address"
            return "IP %s%s\n%s" % (ip, ", once only" if st["source"] == "once" else "", sel)
        if st["link"] == "failed" and st["hint"]:
            return st["hint"]
        return sel

    @staticmethod
    def headline(st):
        """The status line: what the badge is on now, and its signal."""
        if st is None:
            return "Wi-Fi unavailable", ""
        link = st["link"]
        if link == "up":
            rssi = st["rssi"]
            return "On " + show(st["ssid"]), ("%d dBm" % rssi) if rssi is not None else ""
        if link == "off":
            return "Off: not connected", ""
        verb = {"joining": "Joining ", "lost": "Lost ", "failed": "Failed "}[link]
        if st["target"] is None:
            return verb.strip(), ""
        return verb + show(st["target"]), ""

    def draw(self, sh):
        if JOIN.unseen:
            # A join left while it ran has ended: its result, once.
            JOIN.unseen = False
            self.message, self.good = JOIN.result
        rows = self.rows(sh)
        n = len(rows)
        self.sel = min(self.sel, n - 1)
        self.drawn = [(r[0], r[-1]) for r in rows]
        st = _status(sh)
        ui.screen(sh, "WI-FI", ui.position(self.sel, n))
        left, right = self.headline(st)
        ui.status(sh, left, right)
        nrows = (ui.message(sh, self.message, self.good, 3) - ui.BODY_Y) // ui.ROW
        self.top = ui.window(self.sel, self.top, n, nrows)
        for i in range(self.top, min(n, self.top + nrows)):
            r = rows[i]
            ui.row(sh, ui.BODY_Y + (i - self.top) * ui.ROW, r[1], r[2], i == self.sel)
        ui.paragraph(sh, ui.DETAIL_Y, rows[self.sel][3])
        verb = {"net": "OPEN", "scan": "SCAN", "hidden": "TYPE", "again": "JOIN", "off": "OFF"}.get(rows[self.sel][0])
        ui.keys(sh, ((("A", verb),) if verb else ()) + (("C", "BACK"),))
        sh.present()

    def key(self, sh, keys):
        if keys & HOME:
            return sh.open_launcher("")
        if keys & C:
            return zeniba_prefs.back(sh)
        rows = self.rows(sh)
        if not resync(self, rows):
            sh.dirty = True
            return
        if keys & (UP | DOWN):
            self.sel = (self.sel + (1 if keys & DOWN else -1)) % len(rows)
            self.message = ""
            return
        if not keys & A:
            return
        kind, arg = rows[self.sel][0], rows[self.sel][4]
        if kind == "net":
            PROF.open(sh, arg, back=M_PAGE)
        elif kind == "scan":
            SCAN.begin(sh)
        elif kind == "hidden":
            FLOW[0] = Flow(origin=M_PAGE)
            KB.ssid(sh)
        elif kind == "again":
            confirm_then(sh, "RECONNECT?", "Join %s again." % show(arg), lambda s: connect(s, arg),
                         lambda s: PAGE.open(s))
        elif kind == "off":
            ASK.open(sh, "WI-FI OFF?", "Wi-Fi goes off and stays off. Saved networks stay.", turn_off,
                     lambda s: PAGE.open(s))


def turn_off(sh):
    try:
        r = sh.wifi.disable()
    except Exception as e:  # noqa: BLE001
        return PAGE.open(sh, "Not turned off: " + _err(e))
    sh.log("wifi off (saved=%r, %d transfers ended)" % (r["saved"], r["interrupted"]))
    if r["saved"]:
        return PAGE.open(sh, "Wi-Fi off. Saved networks kept.", True)
    PAGE.open(sh, "Off now, but not saved: %s. A restart may join." % r["reason"])


# ---- the scan ----

class Scan:
    """The networks around the badge. The scan runs only while this
    screen shows."""

    repeat = UP | DOWN

    def __init__(self):
        self.scanner = None
        self.phase = "idle"  # idle, scanning, waiting, done, failed
        self.why = ""
        self.nets = []
        self.hidden = 0
        self.since = 0  # when the waiting began
        self.retry = 0
        self.sel = 0
        self.top = 0
        self.message = ""

    def awake(self, sh):
        return self.phase in ("scanning", "waiting")

    def begin(self, sh):
        """From the page: a fresh scan."""
        drop_flow()
        self.stop(sh)
        self.sel = self.top = 0
        self.message = ""
        self.since = _ticks()
        sh.open_screen(M_SCAN)
        self.start(sh)

    def back(self, sh, message=""):
        """Back from a later screen: the list as it was."""
        self.message = message
        sh.open_screen(M_SCAN)

    def start(self, sh):
        self.nets, self.hidden, self.why = [], 0, ""
        try:
            if self.scanner is None:
                self.scanner = ws.Scanner()
            ok = self.scanner.start(SCAN_MS)
        except Exception as e:  # noqa: BLE001 - no radio, no driver
            self.phase, self.why = "failed", "error"
            sh.log("wifi scan unavailable: %s" % type(e).__name__)
            sh.dirty = True
            return
        if ok:
            self.phase = "scanning"
        elif self.scanner.reason == ws.R_BUSY and _diff(_ticks(), self.since) < WAIT_MS:
            self.phase = "waiting"
            self.retry = zeniba_shell.time.ticks_add(_ticks(), RETRY_MS)
        else:
            self.phase, self.why = "failed", self.scanner.reason
        sh.dirty = True

    def stop(self, sh):
        """Cancels a running scan and drops the list. Safe in any state."""
        sc = self.scanner
        if sc is not None and (self.phase in ("scanning", "waiting") or sc.state == ws.SCANNING):
            try:
                sc.cancel()
            except Exception as e:  # noqa: BLE001 - nothing else may stop the page
                sh.log("wifi scan cancel raised %s" % type(e).__name__)
            sh.log("wifi scan cancelled")
        self.phase = "idle"
        self.nets, self.hidden = [], 0

    def pause(self, sh):
        """Leaving for a later screen of the page: a running scan ends, a
        finished list stays."""
        if self.phase in ("scanning", "waiting"):
            self.stop(sh)
            self.phase, self.why = "failed", ws.R_CANCELLED

    def step(self, sh):
        sc = self.scanner
        if self.phase == "scanning":
            st = sc.poll()
            if st == ws.DONE:
                self.nets = sorted(sc.results(), key=lambda n: (-n.rssi, n.ssid))
                self.hidden = sc.hidden
                self.phase = "done"
                sh.log("wifi scan done: %d networks, %d hidden" % (len(self.nets), self.hidden))
                sh.dirty = True
            elif st == ws.FAILED:
                if sc.reason == ws.R_BUSY:
                    self.phase = "waiting"
                    self.retry = zeniba_shell.time.ticks_add(_ticks(), RETRY_MS)
                else:
                    self.phase, self.why = "failed", sc.reason
                    sh.log("wifi scan failed: %s" % sc.reason)
                sh.dirty = True
        elif self.phase == "waiting" and _diff(_ticks(), self.retry) >= 0:
            self.start(sh)

    def rows(self, sh):
        out = []
        for n in self.nets:
            right = ("S " if saved_as(sh, n) else "") + ("key" if n.secured else "open") + " %d" % n.rssi
            out.append(("net", n.name, right, n))
        out.append(("hidden", "Hidden network", ("%d heard" % self.hidden) if self.hidden else "", None))
        return out

    def headline(self):
        """The status line; the right side says what the radio cannot see."""
        left = {"scanning": "Scanning", "waiting": "Waiting"}.get(self.phase, "No list")
        if self.phase == "done":
            left = "%d found" % len(self.nets)
        return left, "2.4 GHz only"

    def failure(self):
        return {
            ws.R_BUSY: "The radio stayed busy. B scans again.",
            ws.R_JOINING: "Wi-Fi is joining a network. Scan again when it ends.",
            ws.R_RADIO: "The radio could not be used. B scans again.",
            ws.R_TIMEOUT: "No result in time. B scans again.",
            ws.R_CANCELLED: "Scan stopped. B scans again.",
            ws.R_LOST: "Another scan took over. B scans again.",
        }.get(self.why, "The scan failed. B scans again.")

    def detail(self, row):
        if row[0] == "hidden":
            if self.phase == "done" and not self.nets:
                return "None found. 5 GHz networks never show."
            return "Type a name the scan cannot show."
        n = row[3]
        name, why = joinable(n.ssid)
        facts = "%s, ch %d." % ("Secured" if n.secured else "Open", n.channel)
        if name is None:
            facts = why
        elif [m for m in self.nets if m.ssid == n.ssid and m.secured != n.secured]:
            facts += " The same name is also heard %s." % ("open" if n.secured else "secured")
        if len(n.name) < ui.COLS - len(row[2]) - 2:
            return facts  # the row shows the whole name
        return ui.name_lines(n.name, 1)[0] + "\n" + facts

    def draw(self, sh):
        rows = self.rows(sh)
        n = len(rows)
        self.sel = min(self.sel, n - 1)
        ui.screen(sh, "JOIN NETWORK", ui.position(self.sel, n))
        left, right = self.headline()
        ui.status(sh, left, right)
        text, good = self.message, False
        if not text and self.phase == "failed":
            text = self.failure()
        elif not text and self.phase == "waiting":
            text, good = "An earlier scan is ending. This can take 30 s.", True
        elif not text and self.phase == "scanning":
            text, good = "Scanning...", True
        nrows = (ui.message(sh, text, good) - ui.BODY_Y) // ui.ROW
        self.top = ui.window(self.sel, self.top, n, nrows)
        for i in range(self.top, min(n, self.top + nrows)):
            r = rows[i]
            ui.row(sh, ui.BODY_Y + (i - self.top) * ui.ROW, r[1], r[2], i == self.sel)
        ui.paragraph(sh, ui.DETAIL_Y, self.detail(rows[self.sel]))
        busy = self.phase in ("scanning", "waiting")
        ui.keys(sh, (("A", "SELECT"), ("B", "RESCAN", not busy), ("C", "BACK")))
        sh.present()

    def key(self, sh, keys):
        if keys & HOME:
            self.stop(sh)
            return sh.open_launcher("")
        if keys & C:
            self.stop(sh)
            return PAGE.open(sh)
        rows = self.rows(sh)
        if keys & (UP | DOWN):
            self.sel = (self.sel + (1 if keys & DOWN else -1)) % len(rows)
            self.message = ""
            return
        if keys & B:
            if self.phase not in ("scanning", "waiting"):
                self.message = ""
                self.since = _ticks()
                self.sel = self.top = 0
                self.start(sh)
            return
        if not keys & A:
            return
        row = rows[self.sel]
        if row[0] == "hidden":
            self.pause(sh)
            FLOW[0] = Flow(origin=M_SCAN)
            return KB.ssid(sh)
        net = row[3]
        name, why = joinable(net.ssid)
        if name is None:
            self.message = why
            return
        self.pause(sh)
        if saved_as(sh, net):
            return PROF.open(sh, name, back=M_SCAN)
        FLOW[0] = Flow(name, net.secured, M_SCAN)
        NET.open(sh, "mode")


# ---- one network: how to join ----

class Net:
    """The network's full name, then the security (a typed name) or the
    choice of Join once and Join & save."""

    repeat = UP | DOWN

    def __init__(self):
        self.stage = "mode"
        self.sel = 0
        self.message = ""

    def open(self, sh, stage, message=""):
        self.stage, self.message = stage, message
        self.sel = 0
        sh.open_screen(M_NET)

    def choices(self):
        if self.stage == "security":
            return (("Secured: password", "Needs the network's password. WEP and enterprise do not work."),
                    ("Open: no password", "Anyone nearby can read what an open network carries."))
        return (("Join once", "Not saved. Lasts until a restart, USB disk mode or Sleep."),
                ("Join & save", "Saved after it connects. USB and installed apps can read passwords."))

    def draw(self, sh):
        f = FLOW[0]
        ch = self.choices()
        ui.screen(sh, "SECURITY" if self.stage == "security" else "JOIN", ui.position(self.sel, len(ch)))
        y = ui.name(sh, ui.STATUS_Y + 1, show(f.ssid), ui.TEXT, rows=5)
        if f.secured is not None:
            ui.status(sh, ("Secured" if f.secured else "Open") + ", 2.4 GHz", y=y - 1)
            y += ui.LINE
        y += 2
        for i, c in enumerate(ch):
            ui.row(sh, y, c[0], "", i == self.sel)
            y += ui.ROW
        if self.message:
            ui.message(sh, self.message, False, 3, ui.KEYS_Y - 1)
        else:
            ui.paragraph(sh, max(y + 2, ui.KEYS_Y - 1 - 3 * ui.LINE), ch[self.sel][1], ui.SOFT, rows=3)
        ui.keys(sh, (("A", "SELECT"), ("C", "BACK")))
        sh.present()

    def key(self, sh, keys):
        f = FLOW[0]
        if keys & HOME:
            drop_flow()
            return sh.open_launcher("")
        if keys & C:
            if self.stage == "mode" and f.typed:
                f.secured = None
                return self.open(sh, "security")
            drop_flow()
            return SCAN.back(sh) if f.origin == M_SCAN else PAGE.open(sh)
        if keys & (UP | DOWN):
            self.sel = (self.sel + 1) % 2
            self.message = ""
            return
        if not keys & A:
            return
        if self.stage == "security":
            f.secured = self.sel == 0
        else:
            if self.sel == 1 and f.ssid in _saved(sh)[0]:
                # The same name heard with the other security: saving would
                # replace the saved network's key.
                self.message = "Saved with the other security. Forget that one first to save this."
                return
            f.reset()
            f.save = self.sel == 1
        next_step(sh)


# ---- which saved network to replace ----

class Pick:
    """Four networks are saved: the new one takes the place of one of them,
    and only after it connects."""

    repeat = UP | DOWN

    def __init__(self):
        self.sel = 0
        self.message = ""

    def open(self, sh, message=""):
        self.sel = 0
        self.message = message
        sh.open_screen(M_PICK)

    def draw(self, sh):
        names, _summ = _saved(sh)
        n = len(names)
        self.sel = min(self.sel, max(0, n - 1))
        ui.screen(sh, "REPLACE WHICH?", ui.position(self.sel, n))
        ui.status(sh, "%d saved: the most allowed" % n)
        for i, s in enumerate(names):
            ui.row(sh, ui.BODY_Y + i * ui.ROW, show(s), "", i == self.sel)
        if self.message:
            ui.message(sh, self.message, False, 2, ui.KEYS_Y - 1)
        else:
            ui.paragraph(sh, ui.BODY_Y + 4 * ui.ROW + 2, "Replaced only after the new network connects.",
                         ui.SOFT, rows=3)
        ui.keys(sh, (("A", "REPLACE"), ("C", "BACK")))
        sh.present()

    def key(self, sh, keys):
        if keys & HOME:
            drop_flow()
            return sh.open_launcher("")
        if keys & C:
            return back_to_net(sh)
        names, _summ = _saved(sh)
        if not names:
            return back_to_net(sh)
        if keys & (UP | DOWN):
            self.sel = (self.sel + (1 if keys & DOWN else -1)) % len(names)
            return
        if keys & A:
            FLOW[0].replace = names[self.sel]
            next_step(sh)


# ---- confirmations ----

class Ask:
    """A question before something that ends a link, transfers or a file.
    A goes ahead, B and C go back. With a snapshot, A checks what would end
    again and asks once more if more would end now."""

    awake = True

    def __init__(self):
        self.title = ""
        self.lead = ""
        self.yes = None
        self.no = None
        self.check = False  # whether A checks again what would end
        self.snap = None  # what would end when the question was shown
        self.danger = False
        self.note = ""

    def open(self, sh, title, lead, yes, no, check=True, danger=False):
        self.title, self.lead, self.yes, self.no = title, lead, yes, no
        self.check, self.danger, self.note = check, danger, ""
        self.snap = impact(sh)[1] if check else None
        sh.open_screen(M_ASK)

    def malformed(self, sh):
        f = FLOW[0]

        def yes(s):
            f.discard = True
            next_step(s)

        self.open(sh, "REPLACE FILE?", "The saved Wi-Fi file is malformed (%s). Join & save replaces it and "
                  "its networks are lost." % f.malformed, yes, back_to_net, check=False, danger=True)

    def draw(self, sh):
        rail = ui.DANGER if self.danger else ui.KEY
        ui.screen(sh, self.title, rail=rail)
        y = ui.paragraph(sh, ui.STATUS_Y + 2, self.lead, ui.TEXT, rows=5)
        text = impact(sh)[0] if self.check else None
        if text:
            y = ui.paragraph(sh, y + 3, text, ui.KEY, rows=3)
        if self.note:
            ui.message(sh, self.note, False, 2, ui.KEYS_Y - 1)
        ui.keys(sh, (("A", "GO ON"), ("B", "BACK"), ("C", "BACK")), danger="A" if self.danger else None)
        sh.present()

    def key(self, sh, keys):
        if keys & HOME:
            drop_flow()
            return sh.open_launcher("")
        if keys & (B | C):
            return self.no(sh)
        if keys != A or sh.repeating:
            return
        now = impact(sh)[1] if self.check else None
        if changed(self.snap, now):
            self.snap = now
            self.note = "Changed since you looked. Check and press A again."
            return
        self.yes(sh)


# ---- the keyboard ----

class Keys:
    """The SET02 keyboard as a screen. Held navigation repeats while it is
    in front. Leaving it any way but Done wipes it."""

    def __init__(self):
        self.kb = None
        self.after = None  # what Done does with the text

    @property
    def repeat(self):
        kb = self.kb
        return kb.repeat if kb is not None and kb.state in (zk.EDITING, zk.CONFIRM) else 0

    def drop(self):
        if self.kb is not None:
            self.kb.wipe()
            self.kb = None
        self.after = None

    def open(self, sh, kb, after):
        self.drop()
        self.kb, self.after = kb, after
        sh.open_screen(M_KB)

    def done(self, sh, text):
        after = self.after
        self.kb = self.after = None
        after(sh, text)

    def cancelled(self, sh):
        self.kb = self.after = None
        f = FLOW[0]
        if f is None:
            return PAGE.open(sh)
        if f.ssid is None:  # a hidden network's name
            drop_flow()
            return SCAN.back(sh) if f.origin == M_SCAN else PAGE.open(sh)
        back_to_net(sh)

    def ssid(self, sh):
        self.open(sh, zk.ssid("Network name", done=self.done, cancel=self.cancelled), self.typed_ssid)

    def typed_ssid(self, sh, text):
        f = FLOW[0]
        names, _summ = _saved(sh)
        if text in names:
            drop_flow()
            return PROF.open(sh, text, "Already saved.", back=f.origin)
        f.ssid, f.secured, f.typed = text, None, True
        next_step(sh)

    def password(self, sh):
        self.open(sh, password_keyboard("Password", self.done, self.cancelled), self.typed_key)

    def typed_key(self, sh, text):
        f = FLOW[0]
        f.key = text
        next_step(sh)

    def rekey(self, sh, ssid):
        def typed(s, text):
            PROF.rekey(s, ssid, text)

        def cancelled(s):
            self.kb = self.after = None
            PROF.open(s, ssid)

        self.open(sh, password_keyboard("New password", self.done, cancelled), typed)

    def draw(self, sh):
        self.kb.draw(sh)

    def key(self, sh, keys):
        self.kb.key(sh, keys)


def need_key(text):
    """A secured network needs a password: empty would make it open."""
    if not text:
        return "Enter the password."
    return zk.wpa2_problem(text)


def password_keyboard(title, done, cancel):
    """zk.wifi_key() for a secured network: hidden, never filled in, and
    Done refuses an empty password."""
    return zk.Keyboard(title, "", limit=zk.KEY_HEX, secret=True, validate=need_key, limit_for=zk.wpa2_limit,
                       done=done, cancel=cancel)


# ---- joining ----

class Join:
    """A join in progress and how it ended."""

    def __init__(self):
        self.kind = None  # "trial" or "saved"
        self.n = 0
        self.ssid = None
        self.flow = None
        self.prev = None
        self.since = 0
        self.secs = -1
        self.result = None  # (text, good) once it ended
        self.actions = []  # (label, fn)
        self.sel = 0
        self.unseen = False  # it ended while the wearer was elsewhere

    repeat = UP | DOWN

    def awake(self, sh):
        return self.result is None

    def running(self):
        return self.kind is not None and self.result is None

    def trial(self, sh, n, flow):
        self.kind, self.n, self.ssid, self.flow, self.prev = "trial", n, flow.ssid, flow, flow.prev
        FLOW[0] = None
        self._open(sh)

    def saved(self, sh, ssid, prev):
        self.kind, self.n, self.ssid, self.flow, self.prev = "saved", 0, ssid, None, prev
        drop_flow()
        self._open(sh)

    def _open(self, sh):
        self.since = _ticks()
        self.result, self.actions, self.sel, self.secs, self.unseen = None, [], 0, -1, False
        sh.open_screen(M_JOIN)
        self.step(sh)

    def say(self, sh, text):
        self.result, self.actions, self.sel = (text, False), [("Done", lambda s: PAGE.open(s))], 0
        sh.open_screen(M_JOIN)

    def offer(self, failed):
        acts = []
        f = self.flow
        if failed and f is not None:
            def again(s):
                f.key = None
                FLOW[0] = f
                next_step(s)
            acts.append(("Try again", again))
        prev = self.prev
        if failed and prev is not None and prev != self.ssid:
            acts.append(("Rejoin " + show(prev), lambda s: confirm_then(
                s, "REJOIN?", "Join %s again." % show(prev), lambda t: rejoin(t, prev), lambda t: PAGE.open(t))))
        acts.append(("Done", lambda s: PAGE.open(s, sel=0)))
        return acts

    def step(self, sh):
        if self.result is not None:
            return
        w = sh.wifi
        if self.kind == "trial":
            t = w.trial()
            if t is None or t["n"] != self.n:
                return self.end(sh, "Another join replaced this one.", False, True)
            ph = t["phase"]
            if ph == w.T_CONNECTED:
                self.end(sh, "Connected. Not saved: lasts until a restart, USB disk mode or Sleep.", True, False)
            elif ph == w.T_SAVED:
                self.end(sh, "Connected and saved.", True, False)
            elif ph == w.T_NOT_SAVED:
                self.end(sh, "Connected, but NOT saved: %s." % t["reason"], False, False)
            elif ph == w.T_FAILED:
                text = "Not connected. " + (t["hint"] or "The join failed.")
                if self.flow is not None and self.flow.save:
                    text += " Nothing saved."
                self.end(sh, text, False, True)
            elif ph == w.T_CANCELLED:
                st = _status(sh)
                off = st is None or st["link"] == "off"
                self.end(sh, "Join cancelled." + (" Wi-Fi is off." if off else ""), False, True)
        else:
            st = _status(sh)
            if st is None:
                return self.end(sh, "No Wi-Fi.", False, True)
            if st["link"] == "up" and st["ssid"] == self.ssid:
                self.end(sh, "Connected.", True, False)
            elif st["link"] == "failed":
                self.end(sh, "Not connected. %s The badge tries again by itself." % st["hint"], False, True)
            elif st["link"] == "off":
                self.end(sh, "Wi-Fi is off.", False, True)
        if self.result is None:
            secs = _diff(_ticks(), self.since) // 1000
            if secs != self.secs:
                self.secs = secs
                sh.dirty = sh.dirty or sh.mode == M_JOIN

    def end(self, sh, text, good, failed):
        self.result = (text, good)
        self.actions = self.offer(failed)
        self.sel = 0
        sh.log("wifi join ended: %s" % ("ok" if good else "not connected" if failed else "not saved"))
        self.flow = None if not failed else self.flow
        if sh.mode == M_JOIN:
            sh.dirty = True
        else:
            # Shown once on the page, the next time it is drawn.
            self.unseen = True
            sh.dirty = sh.dirty or sh.mode == M_PAGE

    def draw(self, sh):
        ui.screen(sh, "JOINING" if self.result is None else "JOIN", "" if self.result else "%d s" % max(0, self.secs))
        y = ui.name(sh, ui.STATUS_Y + 1, show(self.ssid), ui.TEXT, rows=5)
        if self.result is None:
            ui.paragraph(sh, y + 4, "Waiting for the network and an address.", ui.SOFT, rows=2)
            if self.kind == "trial":
                ui.keys(sh, (("B", "CANCEL"), ("C", "BACK")))
            else:
                ui.keys(sh, (("C", "BACK"),))
            return sh.present()
        top = ui.message(sh, self.result[0], self.result[1], 4, ui.KEYS_Y - 1)
        rows = self.actions
        y0 = max(y + 2, top - len(rows) * ui.ROW - 2)
        for i, a in enumerate(rows):
            ui.row(sh, y0 + i * ui.ROW, a[0], "", i == self.sel)
        ui.keys(sh, (("A", "SELECT"), ("C", "BACK")))
        sh.present()

    def key(self, sh, keys):
        if keys & HOME:
            return sh.open_launcher("")
        if keys & C:
            return PAGE.open(sh)
        if self.result is None:
            if keys & B and self.kind == "trial":
                sh.wifi.cancel_join()
                sh.log("wifi join cancelled")
                self.step(sh)
            return
        if keys & (UP | DOWN):
            self.sel = (self.sel + (1 if keys & DOWN else -1)) % len(self.actions)
        elif keys & A and not sh.repeating:
            self.actions[self.sel][1](sh)


# ---- one saved network ----

class Prof:
    """Connect or Reconnect, Change password, Forget."""

    repeat = UP | DOWN

    def __init__(self):
        self.ssid = None
        self.sel = 0
        self.message = ""
        self.good = False
        self.back = M_PAGE
        self.drawn = []

    def open(self, sh, ssid, message="", good=False, back=None):
        drop_flow()
        if ssid != self.ssid or back is not None:
            self.sel = 0
        self.ssid, self.message, self.good = ssid, message, good
        if back is not None:
            self.back = back
        sh.open_screen(M_PROF)

    def rows(self, sh):
        st = _status(sh)
        live = st is not None and st["link"] == "up" and st["ssid"] == self.ssid
        out = [("again", "Reconnect", "Leaves and joins this network again.") if live else
               ("connect", "Connect", "Makes it the saved choice and joins it.")]
        # An open network has no password to change: typing one would turn
        # it into a secured network that never joins.
        if secured_saved(sh, self.ssid):
            out.append(("rekey", "Change password", "Type the new one. Used at the next join."))
        out.append(("forget", "Forget", "Removes it from the badge. Asks first."))
        return out

    def draw(self, sh):
        names, summ = _saved(sh)
        if self.ssid not in names:
            ui.screen(sh, "NETWORK")
            ui.paragraph(sh, ui.BODY_Y, "This network is no longer saved.", ui.TEXT)
            ui.keys(sh, (("C", "BACK"),))
            return sh.present()
        rows = self.rows(sh)
        self.sel = min(self.sel, len(rows) - 1)
        self.drawn = [(r[0], r[-1]) for r in rows]
        ui.screen(sh, "SAVED NETWORK", ui.position(self.sel, len(rows)))
        y = ui.name(sh, ui.STATUS_Y + 1, show(self.ssid), ui.TEXT, rows=5)
        secured = [n["secured"] for n in summ["networks"] if n["ssid"] == self.ssid][0]
        ui.status(sh, ("Secured" if secured else "Open") + (", saved choice" if summ["selected"] == self.ssid
                                                             else ""), y=y - 1)
        y += ui.LINE + 2
        for i, r in enumerate(rows):
            ui.row(sh, y + i * ui.ROW, r[1], "", i == self.sel)
        if self.message:
            ui.message(sh, self.message, self.good, 3, ui.KEYS_Y - 1)
        else:
            ui.paragraph(sh, ui.DETAIL_Y, rows[self.sel][2])
        ui.keys(sh, (("A", "SELECT"), ("C", "BACK")))
        sh.present()

    def leave(self, sh):
        if self.back == M_SCAN:
            self.back = M_PAGE
            return SCAN.back(sh)
        PAGE.open(sh)

    def key(self, sh, keys):
        if keys & HOME:
            return sh.open_launcher("")
        if keys & C:
            return self.leave(sh)
        names, _summ = _saved(sh)
        if self.ssid not in names:
            return
        rows = self.rows(sh)
        if not resync(self, rows):
            sh.dirty = True
            return
        if keys & (UP | DOWN):
            self.sel = (self.sel + (1 if keys & DOWN else -1)) % len(rows)
            self.message = ""
            return
        if not keys & A:
            return
        ssid, kind = self.ssid, rows[self.sel][0]
        if kind in ("connect", "again"):
            confirm_then(sh, "CONNECT?", "Join %s." % show(ssid), lambda s: connect(s, ssid),
                         lambda s: self.open(s, ssid))
        elif kind == "rekey":
            KB.rekey(sh, ssid)
        else:
            st = _status(sh)
            using = st is not None and ssid in (st["ssid"], st["target"])
            lead = "Forget %s? Its password is deleted." % show(ssid)
            if using:
                lead += " Wi-Fi goes off."
            ASK.open(sh, "FORGET?", lead, lambda s: self.forget(s, ssid), lambda s: self.open(s, ssid),
                     check=using, danger=True)

    def rekey(self, sh, ssid, text):
        if not secured_saved(sh, ssid):
            # Changed under the keyboard: never give an open network a key.
            return self.open(sh, ssid, "Not changed: it is not saved as a secured network.")
        try:
            sh.wifi.edit(ssid, key=text)
        except Exception as e:  # noqa: BLE001
            return self.open(sh, ssid, "Not changed: " + _err(e))
        sh.log("wifi password changed")
        self.open(sh, ssid, "Password changed. Used at the next join.", True)

    def forget(self, sh, ssid):
        try:
            r = sh.wifi.forget_network(ssid)
        except Exception as e:  # noqa: BLE001
            return self.open(sh, ssid, "Not forgotten: " + _err(e))
        sh.log("wifi network forgotten (%d transfers ended)" % r["interrupted"])
        PAGE.open(sh, "Forgotten." + (" Wi-Fi is off." if r["disconnected"] else ""), True)


# ---- attach ----

PAGE = Page()
SCAN = Scan()
NET = Net()
PICK = Pick()
ASK = Ask()
KB = Keys()
JOIN = Join()
PROF = Prof()
ACTIVE = [False]


def cleanup(sh):
    """Everything the page holds ends: on any way out of its screens."""
    SCAN.stop(sh)
    KB.drop()
    drop_flow()
    ACTIVE[0] = False


def step(sh):
    mode = sh.mode
    if JOIN.running() and mode != M_JOIN:
        # A join left with C or HOME goes on; only its result is kept.
        JOIN.step(sh)
    if mode not in MODES:
        if ACTIVE[0]:
            cleanup(sh)
        return
    ACTIVE[0] = True
    if mode == M_SCAN:
        SCAN.step(sh)
    else:
        SCAN.pause(sh)
    if mode != M_KB:
        KB.drop()
    if mode == M_JOIN:
        JOIN.step(sh)
    elif mode == M_PAGE:
        watch(PAGE, sh)
    elif mode == M_PROF and PROF.ssid in _saved(sh)[0]:
        watch(PROF, sh)


def _open(sh, keys):
    PAGE.sel = PAGE.top = 0
    if JOIN.running() and JOIN.kind == "trial":
        # Back while a join still runs: its screen, where B cancels it.
        return sh.open_screen(M_JOIN)
    PAGE.open(sh)


def _detail(sh):
    st = _status(sh)
    left, right = Page.headline(st)
    return left + (", " + right if right else "")


def attach(sh):
    for mode, scr in ((M_PAGE, PAGE), (M_SCAN, SCAN), (M_NET, NET), (M_PICK, PICK), (M_ASK, ASK), (M_KB, KB),
                      (M_JOIN, JOIN), (M_PROF, PROF)):
        sh.add_screen(mode, scr)
    zeniba_prefs.add_page(sh, ORDER, "Wi-Fi", _open, _detail)
    sh.on("step", lambda: step(sh))

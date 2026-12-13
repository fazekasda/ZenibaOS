# SPDX-License-Identifier: Apache-2.0
#
# SET06 fixture: the Wi-Fi page of Settings (docs/wifi-settings.md), driven
# through the U01 shell with button presses on the U03 image's modules,
# the SET02 keyboard, the SET03 trial joins of zeniba_wifi and the SET05
# zeniba_wifiscan helper.
#
#   micropython -X heapsize=96M wifi.py <src> <fakes> <volumes test dir>
#
# The radio is simulated on the shell's virtual clock: a Port whose join
# comes up only for a network that is on the air with the right key, a
# network.WLAN stand-in for the scan helper, and the scan calls of the
# _zeniba_net stand-in. Every SSID and key here is synthetic. Prints
# "wifi: ok". With ZENIBA_SHOTS set it also prints the draw calls of each
# named frame, one "SHOT" line each, for the preview.
import json
import os
import sys

import shellkit
from shellkit import A, B, BASE, C, DOWN, HOME, UP, board, check, dev, h, press, run, shell, volume, z  # noqa: F401
import _zeniba_net

PAGE_MODULES = ("zeniba_prefs", "zeniba_files", "zeniba_display", "zeniba_device", "zeniba_keyboard",
                "zeniba_wifiscan", "zeniba_wifi_page")
shellkit.EXTRA = shellkit.EXTRA + PAGE_MODULES
SHOTS = os.getenv("ZENIBA_SHOTS")
W, H = 160, 120
PANEL, RULE, FOCUS, KEY, DANGER, CANVAS = 0x116C, 0x2AB2, 0x47BD, 0xFE8B, 0xFBAD, 0x0064
SEEN = []

# Synthetic networks. LAB is shellkit.WIFI's saved and selected network.
LAB, LAB_KEY = "lab-net", "synthetic-key-1"
CAFE = "cafe-open"
HOMENET, HOME_KEY = "home-net", "synthetic-home-key"
GUEST, GUEST_KEY = "guest-net", "synthetic-guest-9"
SLOW = "slow-net"
HIDDEN, HIDDEN_KEY = "hid-net", "synthetic-hidden-3"
WRONG = "wrong-pass-77"
NEWKEY = "synthetic-new-key"
UTF8 = "Caf\xe9-net"  # e acute: 9 bytes of UTF-8
LONG = b"\x80" * 32  # 32 bytes that are not UTF-8: 128 characters escaped
CTRL = b"tab\tnet"
SECRETS = (LAB_KEY, HOME_KEY, GUEST_KEY, HIDDEN_KEY, WRONG, NEWKEY, "synthetic-k2", "synthetic-k3",
           "synthetic-k4")
NAMES = (LAB, CAFE, HOMENET, GUEST, SLOW, HIDDEN, UTF8, "net-2", "net-3", "net-4")


# ---- the radio ----

AIR = {}  # ssid: {"key", "rssi", "up_after" (None: never answers), "dhcp"}
JOINS = []  # the SSIDs the port was asked to join, in order
CUR = [None]  # the port of the current service
RADIO = {"on": False, "toggles": []}  # the WLAN interface a scan brings up


def on_air(**nets):
    AIR.clear()
    AIR[LAB] = {"key": LAB_KEY, "rssi": -48}
    AIR[CAFE] = {"key": "", "rssi": -61}
    AIR[HOMENET] = {"key": HOME_KEY, "rssi": -70}
    AIR[GUEST] = {"key": GUEST_KEY, "rssi": -55}
    AIR[UTF8] = {"key": "", "rssi": -80}
    AIR[SLOW] = {"key": "", "rssi": -66, "up_after": None}
    AIR[HIDDEN] = {"key": HIDDEN_KEY, "rssi": -58}
    AIR.update(nets)


_BASE_PORT = dev.Port


class WifiPort(_BASE_PORT):
    """The fixture radio: the link comes up only for a network on the air
    with its key, after its up_after, with an address unless dhcp is off.
    join_status() gives the CYW43 codes the service turns into reasons."""

    def __init__(self):
        _BASE_PORT.__init__(self)
        self.cfg = None
        CUR[0] = self

    def join(self, config):
        _BASE_PORT.join(self, config)
        self.cfg = dict(config)
        JOINS.append(config["ssid"])

    def leave(self):
        _BASE_PORT.leave(self)
        self.cfg = None

    def _net(self):
        return AIR.get(self.cfg["ssid"]) if self.cfg else None

    def _age(self):
        return z._ticks_ms() - self.joined

    def _right(self):
        n = self._net()
        return n is not None and n["key"] == self.cfg.get("key", "")

    def link_up(self):
        if self.joined is None or not self._right():
            return False
        n = self._net()
        up = n.get("up_after", 300)
        return up is not None and n.get("dhcp", True) and self._age() >= up

    def join_failed(self):
        return self.joined is not None and not self._right() and self._age() >= 200

    def join_status(self):
        if self.joined is None:
            return 0
        n = self._net()
        if n is None:
            return -2
        if not self._right():
            return -3
        if not n.get("dhcp", True):
            return 2
        return 3 if self.link_up() else 1

    def rssi(self):
        n = self._net()
        return n["rssi"] if n else None

    def ip(self):
        return "192.168.4.20"

    def set_power_save(self, on):
        pass


class WLAN:
    def __init__(self, iface):
        self.iface = iface

    def active(self, on=None):
        port = CUR[0]
        if on is None:
            return RADIO["on"] or (port is not None and port.joined is not None)
        RADIO["on"] = bool(on)
        RADIO["toggles"].append(bool(on))

    def status(self, what=None):
        port = CUR[0]
        if port is None or port.joined is None:
            return 0
        s = port.join_status()
        return 3 if s == 3 else s


class Network:
    STA_IF = 0
    WLAN = WLAN


sys.modules["network"] = Network()
dev.Port = WifiPort


# ---- the scan ----

ROWS = []  # what a scan hears: (ssid bytes, rssi, secured, channel), in no order
SCAN = {"token": 0, "active": False, "done": False, "cancelled": False, "at": 0, "ms": 1500, "hidden": 1,
        "drain_until": 0, "starts": 0, "cancels": 0, "completed": 0}


def air_rows():
    """Each network on the air, scrambled, plus the odd names."""
    del ROWS[:]
    for name in (HOMENET, LAB, UTF8, CAFE, GUEST, SLOW):
        n = AIR[name]
        ROWS.append((name.encode(), n["rssi"], n["key"] != "", 6))
    ROWS.append((LONG, -90, True, 11))
    ROWS.append((CTRL, -85, False, 1))
    ROWS.append((LAB.encode(), -75, False, 3))  # the same name, open: a look-alike


def _now():
    return z._ticks_ms()


def scan_active():
    return SCAN["active"] or _now() < SCAN["drain_until"]


def scan_start(timeout_ms):
    if not 1000 <= timeout_ms <= 30000:
        raise ValueError("timeout")
    if scan_active():
        raise OSError(16)
    if not RADIO["on"] and not (CUR[0] is not None and CUR[0].joined is not None):
        raise OSError(1)
    SCAN["token"] += 1
    SCAN.update(active=True, done=False, cancelled=False, at=_now())
    SCAN["starts"] += 1
    return SCAN["token"]


def scan_poll(token):
    if token != SCAN["token"]:
        raise ValueError("token")
    if SCAN["cancelled"]:
        return _zeniba_net.SCAN_ECANCELLED
    if SCAN["active"] and _now() - SCAN["at"] >= SCAN["ms"]:
        SCAN.update(active=False, done=True)
        SCAN["completed"] += 1
    return len(ROWS) if SCAN["done"] else None


def scan_results(token):
    if token != SCAN["token"] or not SCAN["done"]:
        raise ValueError("token")
    return list(ROWS), SCAN["hidden"]


def scan_cancel(token):
    if token != SCAN["token"]:
        return
    if SCAN["active"]:
        SCAN["cancels"] += 1
        SCAN.update(active=False, cancelled=True)
    SCAN["done"] = False


_init = _zeniba_net.init


def init():
    if SCAN["active"]:
        SCAN.update(active=False, cancelled=True)
    _init()


_zeniba_net.scan_active = scan_active
_zeniba_net.scan_start = scan_start
_zeniba_net.scan_poll = scan_poll
_zeniba_net.scan_results = scan_results
_zeniba_net.scan_cancel = scan_cancel
_zeniba_net.init = init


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


def screen_text():
    return " ".join(texts())


def strip(y=109):
    t = [o for o in shown() if o[0] == "text" and o[2] == y + 2]
    return [(t[i][3], t[i + 1][3]) for i in range(0, len(t) - 1, 2)]


def focus():
    bars = [o for o in shown() if o[0] == "fill" and o[5] == FOCUS and o[1] == 0 and o[3] == W]
    if len(bars) != 1:
        return None
    return [o[3] for o in shown() if o[0] == "text" and inside(box(o), box(bars[0]))]


def band(color):
    bars = [o for o in shown() if o[0] == "fill" and o[5] == color and o[1] == 0 and o[3] == W and 11 < o[2] < 109]
    return " ".join(o[3] for o in shown() if o[0] == "text" and bars and inside(box(o), box(bars[-1])))


def shot(name):
    bad = faults(shown())
    check(not bad, "%s: inside the panel, no overlap, readable (%r)" % (name, bad[:2]))
    SEEN.append(name)
    if SHOTS:
        for o in shown():
            if o[0] == "fill":
                print("SHOT F %d %d %d %d %d" % o[1:])
            else:
                print("SHOT T %d %d %d %d %s" % (o[1], o[2], o[4], o[5], o[3]))
        print("SHOT P " + name)


def redraw(sh):
    sh.dirty = True
    run(sh, 10)


# ---- the badge ----

def boot(wifi=shellkit.WIFI, selection=("clock", None), **nets):
    """A badge with the clock in front, the Wi-Fi file wifi (None: no file)
    and the networks on the air."""
    on_air(**nets)
    air_rows()
    del JOINS[:]
    CUR[0] = None
    RADIO.update(on=False, toggles=[])
    SCAN.update(token=0, active=False, done=False, cancelled=False, ms=1500, hidden=1, drain_until=0, starts=0,
                cancels=0, completed=0)
    volume(BASE, selection, wifi=wifi)
    sh = shell()
    run(sh, 600)
    return sh


def P():
    return sys.modules["zeniba_wifi_page"]


def W_():
    return sys.modules["zeniba_wifi"]


def file():
    try:
        return json.loads(h.read("/system/wifi.json"))
    except OSError:
        return None


def raw_file():
    try:
        return h.read("/system/wifi.json")
    except OSError:
        return None


def record(selected, *nets):
    return json.dumps({"v": 1, "selected": selected,
                       "networks": [{"ssid": s, "key": k} for s, k in nets]}).encode()


def page(sh):
    """The Wi-Fi page from wherever the shell is."""
    if sh.mode == "app":
        press(sh, HOME)
    elif sh.mode != "launcher":
        sh.open_launcher("")
    check(shellkit.open_setting(sh, "Wi-Fi") and sh.mode == "wifi", "Wi-Fi opens from Settings (%r)" % sh.mode)


def row(sh, label):
    """Selects the page's row whose label starts with label."""
    scr = sh.screens[sh.mode][0]
    labels = [r[1] for r in scr.rows(sh)]
    hit = [i for i, l in enumerate(labels) if l.startswith(label)]
    check(hit, "%s lists %r (%r)" % (sh.mode, label, labels))
    for _ in range((hit[0] - scr.sel) % len(labels)):
        press(sh, DOWN)
    return scr


def scan(sh):
    """The scan screen with the finished list."""
    page(sh)
    row(sh, "Join a network")
    press(sh, A)
    check(sh.mode == "wifiscan" and P().SCAN.phase == "scanning", "A on Join a network starts a scan (%r %r)"
          % (sh.mode, P().SCAN.phase))
    run(sh, 1600)
    check(P().SCAN.phase == "done", "the scan finishes in the loop (%r)" % (P().SCAN.phase,))
    return P().SCAN


def pick(sh, name):
    """A on the scanned network shown as name."""
    scr = sh.screens["wifiscan"][0]
    labels = [r[1] for r in scr.rows(sh)]
    check(name in labels, "the scan lists %r (%r)" % (name, labels))
    for _ in range((labels.index(name) - scr.sel) % len(labels)):
        press(sh, DOWN)
    press(sh, A)


def choose(sh, i):
    """The i-th choice of the Join screen."""
    scr = sh.screens[sh.mode][0]
    for _ in range((i - scr.sel) % 2):
        press(sh, DOWN)
    press(sh, A)


def kb():
    return P().KB.kb


def type_text(sh, text):
    """Types text on the keyboard in front with real presses."""
    import zeniba_keyboard as zk

    for ch in text:
        k = kb()
        if ch == " ":
            target_page = k.page
        else:
            target_page = [i for i, p in enumerate(zk.PAGES) if [r for r in p[1] if ch in r]]
            target_page = k.page if k.page in target_page else target_page[0]
        while kb().page != target_page:
            while kb().row != 3:
                press(sh, DOWN, 1)
            while kb().at() != "page":
                press(sh, C, 1)
            press(sh, B, 1)
        k = kb()
        rows = zk.PAGES[k.page][1]
        r = 3 if ch == " " else [i for i, line in enumerate(rows) if ch in line][0]
        while kb().row != r:
            press(sh, DOWN, 1)
        want = "space" if ch == " " else ch
        while kb().at() != want:
            press(sh, C, 1)
        press(sh, B, 1)


def to_key(sh, name):
    """The cursor on an action key."""
    while kb().row != 3:
        press(sh, DOWN, 1)
    while kb().at() != name:
        press(sh, C, 1)


def done(sh):
    to_key(sh, "done")
    press(sh, B)


def leaks():
    """What a scan left behind: a running native scan, an interface it
    brought up, or a helper still scanning."""
    out = []
    if SCAN["active"]:
        out.append("native scan active")
    if RADIO["on"]:
        out.append("interface left up")
    sc = P().SCAN.scanner
    if sc is not None and sc.state == "scanning":
        out.append("helper scanning")
    if P().SCAN.phase in ("scanning", "waiting"):
        out.append("page phase " + P().SCAN.phase)
    return out


def clean(sh, what):
    """No key in a log line, an event or a frame, and no SSID in a log
    line."""
    frames = [s for f in board._state["frames"] for s in f[2]]
    logs = sh.logged.lines
    events = repr(sh.events)
    bad = [k for k in SECRETS if [l for l in logs if k in l] or k in events or [s for s in frames if k in s]]
    check(not bad, "%s: no key in the log, the events or a frame (%r)" % (what, bad))
    named = [n for n in NAMES if [l for l in logs if n in l]]
    check(not named, "%s: no SSID in the log (%r)" % (what, named))


def link(sh):
    return W_().status()["link"]


# ---- cases ----

def case_attach():
    h.case("attach: Wi-Fi is the first page; status, saved networks and actions; back with C")
    sh = boot()
    press(sh, HOME)
    check(shellkit.select(sh, "Settings"), "Settings listed")
    press(sh, A)
    labels = [i.label for i in sh.screens["settings"][0].items(sh)]
    check(labels == ["Wi-Fi", "Display", "Set clock", "Boot apps"], "Wi-Fi first, at order 10 (%r)" % (labels,))
    check("On lab-net" in screen_text(), "the menu says what Wi-Fi is on (%r)" % (screen_text(),))
    press(sh, A)
    check(sh.mode == "wifi", "A opens the page")
    shot("wifi")
    check("On lab-net" in texts() and "-48 dBm" in texts(), "the status line: live network and signal (%r)"
          % (texts(),))
    rows = [r[1] for r in sh.screens["wifi"][0].rows(sh)]
    check(rows == ["Status", LAB, "Join a network", "Hidden network", "Reconnect", "Wi-Fi off"],
          "status, the saved network, then the actions (%r)" % (rows,))
    check(strip() == [("C", "BACK")] and "IP 192.168.4.20" in screen_text() and "Saved choice: lab-net"
          in screen_text(), "status detail: address and the saved choice (%r %r)" % (strip(), screen_text()))
    press(sh, DOWN)
    check(focus() == [">" + LAB, "on"] and strip()[0] == ("A", "OPEN"), "the live network is tagged on (%r)"
          % (focus(),))
    press(sh, C)
    check(sh.mode == "settings" and ">Wi-Fi" in screen_text(), "C goes back to Settings on its row")
    press(sh, A)
    press(sh, HOME)
    check(sh.mode == "launcher", "HOME goes to the launcher")
    clean(sh, "attach")
    h.down()


def case_scan():
    h.case("scan: on demand, strongest first, security and saved labels, 2.4 GHz, hidden count")
    sh = boot()
    s = scan(sh)
    shot("wifi-scan")
    names = [n.name for n in s.nets]
    check(names == [LAB, GUEST, CAFE, SLOW, HOMENET, LAB, "Caf\\xc3\\xa9-net", "tab\\x09net", "\\x80" * 32],
          "strongest first, every network kept (%r)" % (names,))
    rows = s.rows(sh)
    check(rows[0][2] == "S key -48" and rows[1][2] == "key -55" and rows[2][2] == "open -61",
          "secured, open and saved labels with the signal (%r)" % ([r[2] for r in rows[:3]],))
    check(rows[5][2] == "open -75", "the open look-alike of a saved name is not marked saved (%r)" % (rows[5][2],))
    check(rows[-1][1] == "Hidden network" and rows[-1][2] == "1 heard", "a Hidden network row ends the list, "
          "with the hidden networks heard (%r)" % (rows[-1],))
    check("2.4 GHz only" in texts() and "9 found" in texts(), "the count and the band limit (%r)" % (texts(),))
    check(strip() == [("A", "SELECT"), ("B", "RESCAN"), ("C", "BACK")], "keys of the list (%r)" % (strip(),))
    check(not leaks() and RADIO["toggles"] == [], "the radio was up for the link; nothing toggled (%r %r)"
          % (leaks(), RADIO["toggles"]))
    # A look-alike: the detail says so.
    for _ in range(5):
        press(sh, DOWN)
    check("also heard secured" in screen_text(), "the look-alike's detail names the other (%r)" % (screen_text(),))
    press(sh, A)
    check(sh.mode == "wifinet", "the look-alike is not the saved network")
    choose(sh, 1)
    check(sh.mode == "wifinet" and "other security" in screen_text() and kb() is None,
          "Join & save of the look-alike is refused: it would replace the saved key (%r)" % (screen_text(),))
    press(sh, C)
    # B rescans, also repeatedly.
    for i in range(3):
        press(sh, B)
        check(s.phase == "scanning" and strip()[1] == ("B", "RESCAN"), "B rescans (%d)" % i)
        press(sh, B)
        check(SCAN["starts"] == 2 + i, "B while scanning starts nothing (%r)" % (SCAN["starts"],))
        run(sh, 1600)
    check(s.phase == "done" and SCAN["completed"] == 4 and not leaks(), "four scans, each finished (%r)"
          % (SCAN,))
    h.down()

    h.case("scan: radio off, nothing saved: up for the scan, down again after it")
    sh = boot(wifi=None)
    s = scan(sh)
    check(RADIO["toggles"] == [True, False] and not leaks(), "up and down again (%r %r)" % (RADIO["toggles"],
                                                                                          leaks()))
    check(JOINS == [], "a scan never joins (%r)" % (JOINS,))
    h.down()

    h.case("scan: an earlier scan still draining: the page waits and retries, then lists")
    sh = boot(wifi=None)
    SCAN["drain_until"] = z._ticks_ms() + 3000
    page(sh)
    row(sh, "Join a network")
    press(sh, A)
    check(P().SCAN.phase == "waiting" and "An earlier scan is ending" in screen_text(),
          "busy: waiting, and it says why (%r)" % (screen_text(),))
    shot("wifi-scan-waiting")
    check(RADIO["toggles"] == [], "a busy start does not touch the radio (%r)" % (RADIO["toggles"],))
    check(not sh.can_blank(), "the panel stays lit while it waits")
    run(sh, 3200)
    check(P().SCAN.phase == "scanning" and SCAN["starts"] == 1, "accepted once the drain ends (%r)" % (SCAN,))
    run(sh, 1600)
    check(P().SCAN.phase == "done" and not leaks(), "and lists (%r)" % (leaks(),))
    h.down()

    h.case("scan: Wi-Fi joining: refused without touching the join; failures say why")
    sh = boot(**{LAB: {"key": LAB_KEY, "rssi": -48, "up_after": None}})
    page(sh)
    row(sh, "Join a network")
    press(sh, A)
    check(P().SCAN.phase == "failed" and P().SCAN.why == "joining" and "joining a network" in screen_text(),
          "refused while the service joins (%r)" % (screen_text(),))
    check(SCAN["starts"] == 0 and JOINS == [LAB], "no scan started, the join untouched (%r)" % (JOINS,))
    press(sh, C)
    h.down()


def exits(sh, how):
    """Starts a scan and leaves the scan screen by how."""
    page(sh)
    row(sh, "Join a network")
    press(sh, A)
    check(P().SCAN.phase == "scanning" and SCAN["active"], "%s: scanning" % how)
    if how == "C":
        press(sh, C)
    elif how == "HOME":
        press(sh, HOME)
    elif how == "takeover":
        sh.open_launcher("taken over")
        run(sh, 10)
    elif how == "another screen":
        sh.open_screen("display")
        run(sh, 10)
    elif how == "error":
        real = P().Scan.headline
        P().Scan.headline = lambda self: 1 // 0
        try:
            redraw(sh)
        finally:
            P().Scan.headline = real
    elif how == "hidden":
        row(sh, "Hidden network")
        press(sh, A)
        check(sh.mode == "wifikb", "hidden: the name keyboard")
    elif how == "network service stopped":
        sh.stop_guests()
        sh.start_network()
        run(sh, 10)


def case_scan_exits():
    for how in ("C", "HOME", "takeover", "another screen", "error", "hidden", "network service stopped"):
        h.case("scan: leaving by %s cancels the scan at once; no session left" % how)
        sh = boot(wifi=None)
        exits(sh, how)
        check(not leaks(), "%s: nothing left running (%r)" % (how, leaks()))
        check(SCAN["cancels"] == 1 or how == "network service stopped",
              "%s: the native scan was cancelled (%r)" % (how, SCAN))
        check(RADIO["toggles"] == [True, False], "%s: the interface is down again (%r)" % (how, RADIO["toggles"]))
        if how == "error":
            check(sh.mode == "launcher" and sh.logged.has("screen wifiscan raised"), "the error is contained")
        run(sh, 2000)
        check(SCAN["completed"] == 0, "%s: no result arrives later (%r)" % (how, SCAN))
        # The next scan starts from a clean state.
        s = scan(sh)
        check(s.phase == "done" and not leaks(), "%s: a new scan works (%r)" % (how, leaks()))
        h.down()


def case_names():
    h.case("names: exact names, escapes for the rest; a name that is not UTF-8 is never joined")
    from zeniba_wifi_page import joinable

    bad = (b"\xc0\xaf", b"\xe0\x80\xaf", b"\xed\xa0\x80", b"\xf4\x90\x80\x80", b"ab\xc3", b"\xff", b"\x00x",
           b"a\x7fb", b"", b"x" * 33, LONG)
    check([joinable(b)[0] for b in bad] == [None] * len(bad), "overlong, surrogate, too high, cut, NUL, DEL, empty, "
          "33 bytes and 32 bytes that are not UTF-8 are refused")
    good = (b"plain", "é中\U0001f600".encode(), b"x" * 32, b"a b<...>c\\")
    check([joinable(b)[0] for b in good] == [b.decode() for b in good], "valid names come back exactly")
    sh = boot()
    s = scan(sh)
    pick(sh, "\\x80" * 32)
    check(sh.mode == "wifiscan" and "not UTF-8" in screen_text() and JOINS == [LAB],
          "refused with the reason, nothing joined (%r %r)" % (screen_text(), JOINS))
    pick(sh, "tab\\x09net")
    check(sh.mode == "wifiscan" and "control characters" in screen_text() and JOINS == [LAB],
          "control characters refused (%r)" % (screen_text(),))
    pick(sh, "Caf\\xc3\\xa9-net")
    check(sh.mode == "wifinet", "a UTF-8 name can be joined")
    shot("wifi-join-choice")
    check("Caf\\xc3\\xa9-net" in texts() and "Open, 2.4 GHz" in texts(), "its escaped name in full (%r)" % (texts(),))
    choose(sh, 0)
    check(sh.mode == "wifiask" and "Leaves lab-net." in screen_text(), "leaving the live network asks first (%r)"
          % (screen_text(),))
    press(sh, A)
    run(sh, 500)
    check(JOINS[-1] == UTF8 and link(sh) == "up" and W_().status()["ssid"] == UTF8,
          "joined with the exact name (%r)" % (JOINS[-1:],))
    h.down()

    h.case("names: a 32-byte name shows whole on the join screen")
    sh = boot(**{"q" * 32: {"key": "", "rssi": -40}})
    ROWS.append((b"q" * 31 + b"\\", -40, False, 6))
    ROWS.append((b"q" * 32, -41, False, 6))
    s = scan(sh)
    pick(sh, "q" * 31 + "\\x5c")
    check(sh.mode == "wifinet" and [t for t in texts() if t.startswith("q")] == ["q" * 26, "q" * 5 + "\\x5c"],
          "the backslash name, whole (%r)" % (texts(),))
    press(sh, C)
    check(sh.mode == "wifiscan" and s.phase == "done", "C goes back to the list as it was")
    h.down()


def case_join_once():
    h.case("join once: an open network, after confirming the live one ends; nothing written")
    sh = boot()
    before = raw_file()
    w0 = h.writes()
    s = scan(sh)
    pick(sh, CAFE)
    check("Not saved. Lasts until a restart, USB disk mode or Sleep." in screen_text(),
          "Join once says how long (%r)" % (screen_text(),))
    choose(sh, 0)
    check(sh.mode == "wifiask" and "Leaves lab-net." in screen_text(), "asks before leaving lab-net")
    shot("wifi-confirm")
    press(sh, B)
    check(sh.mode == "wifinet" and link(sh) == "up" and JOINS == [LAB], "B: nothing changed (%r)" % (JOINS,))
    choose(sh, 0)
    press(sh, A)
    check(sh.mode == "wifijoin" and not sh.can_blank(), "joining; the panel stays lit")
    shot("wifi-joining")
    run(sh, 500)
    shot("wifi-joined-once")
    st = W_().status()
    check(st["ssid"] == CAFE and st["selected"] == LAB and st["source"] == "once",
          "live cafe-open, saved choice still lab-net (%r)" % (st,))
    check("Not saved: lasts until a restart" in screen_text(), "the result says it is not saved")
    check(raw_file() == before and h.writes() == w0, "nothing written")
    press(sh, A)
    check(sh.mode == "wifi" and "On cafe-open" in texts() and "IP 192.168.4.20, once only" in texts()
          and "Saved choice: lab-net" in texts(), "the page shows live and saved apart (%r)" % (texts(),))
    shot("wifi-once")
    # Join once again, at once, to another open network: a true repeat.
    s = scan(sh)
    pick(sh, CAFE)
    choose(sh, 0)
    press(sh, A)
    run(sh, 500)
    check(link(sh) == "up" and JOINS == [LAB, CAFE, CAFE] and raw_file() == before, "a repeat join works")
    clean(sh, "join once")
    h.down()


def case_join_save():
    h.case("join & save: warning, password typed hidden, saved only after the link has an address")
    sh = boot(**{HOMENET: {"key": HOME_KEY, "rssi": -70, "up_after": 2000}})
    before = raw_file()
    s = scan(sh)
    pick(sh, HOMENET)
    choose(sh, 1)
    check(sh.mode == "wifikb" and kb() is not None and len(kb()) == 0 and kb().hidden, "the password keyboard, "
          "empty and hidden (%r)" % (sh.mode,))
    check(sh.screens["wifikb"][0].repeat == 0x17, "held navigation repeats on the keyboard")
    done(sh)
    check(sh.mode == "wifikb" and "Enter the password." in screen_text(), "an empty password is refused (%r)"
          % (screen_text(),))
    type_text(sh, "short")
    done(sh)
    check(sh.mode == "wifikb" and "At least 8" in screen_text(), "a short one too")
    to_key(sh, "bksp")
    for _ in range(5):
        press(sh, B, 1)
    type_text(sh, HOME_KEY)
    shot("wifi-password")
    kbd = kb()
    done(sh)
    check(kbd._n == 0 and bytes(kbd._buf) == bytes(len(kbd._buf)), "Done leaves the buffer zeroed")
    check(sh.mode == "wifiask", "asks before leaving lab-net")
    press(sh, A)
    run(sh, 1000)
    check(link(sh) == "joining" and raw_file() == before, "nothing saved while it joins (%r)" % (link(sh),))
    run(sh, 1200)
    shot("wifi-saved")
    check(file() == {"v": 1, "selected": HOMENET, "networks": [{"ssid": LAB, "key": LAB_KEY},
                                                                {"ssid": HOMENET, "key": HOME_KEY}]},
          "saved and selected after it came up (%r)" % (file(),))
    check("Connected and saved." in screen_text(), "the result says so")
    check(P().FLOW[0] is None, "the flow and its key are gone")
    clean(sh, "join and save")
    h.down()

    h.case("join & save: Join & save warns that passwords are readable")
    sh = boot()
    scan(sh)
    pick(sh, GUEST)
    press(sh, DOWN)
    check("Saved after it connects." in texts() and "USB and installed apps can" in texts()
          and "read passwords." in texts(), "the warning (%r)" % (texts(),))
    shot("wifi-join-save-warning")
    h.down()


FOUR = record(LAB, (LAB, LAB_KEY), ("net-2", "synthetic-k2"), ("net-3", "synthetic-k3"),
              ("net-4", "synthetic-k4"))


def case_full():
    h.case("full: which to replace is asked before typing; replaced only after the join")
    sh = boot(wifi=FOUR)
    before = raw_file()
    scan(sh)
    pick(sh, GUEST)
    choose(sh, 1)
    check(sh.mode == "wifipick" and kb() is None, "the replace question comes before the keyboard (%r)" % sh.mode)
    shot("wifi-replace")
    check("4 saved: the most allowed" in texts(), "it says why (%r)" % (texts(),))
    press(sh, C)
    check(sh.mode == "wifinet", "C goes back to the choice")
    choose(sh, 1)
    press(sh, DOWN)
    press(sh, A)
    check(sh.mode == "wifikb", "then the password")
    type_text(sh, GUEST_KEY)
    done(sh)
    press(sh, A)
    run(sh, 500)
    nets = file()["networks"]
    check([n["ssid"] for n in nets] == [LAB, GUEST, "net-3", "net-4"] and file()["selected"] == GUEST,
          "guest-net took net-2's place (%r)" % ([n["ssid"] for n in nets],))
    h.down()

    h.case("full: a failed join replaces nothing")
    sh = boot(wifi=FOUR)
    before = raw_file()
    scan(sh)
    pick(sh, GUEST)
    choose(sh, 1)
    press(sh, A)
    type_text(sh, WRONG)
    done(sh)
    press(sh, A)
    run(sh, 600)
    check(raw_file() == before and "Nothing saved." in screen_text(), "unchanged (%r)" % (screen_text(),))
    h.down()


def case_malformed():
    h.case("malformed file: shown, and Join & save asks before replacing it")
    sh = boot(wifi=b'{"v": 1, "selected": "x", "networks": "no"}')
    before = raw_file()
    page(sh)
    rows = [r[1] for r in sh.screens["wifi"][0].rows(sh)]
    check(rows[1] == "Saved file malformed", "the page says the file is malformed (%r)" % (rows,))
    scan(sh)
    pick(sh, GUEST)
    choose(sh, 1)
    check(sh.mode == "wifiask" and "malformed" in screen_text() and kb() is None, "asks first, before typing (%r)"
          % (screen_text(),))
    shot("wifi-malformed")
    press(sh, B)
    check(sh.mode == "wifinet" and raw_file() == before, "B keeps the file")
    choose(sh, 1)
    press(sh, A)
    check(sh.mode == "wifikb", "A: then the password")
    type_text(sh, GUEST_KEY)
    done(sh)
    run(sh, 600)
    check(file() == {"v": 1, "selected": GUEST, "networks": [{"ssid": GUEST, "key": GUEST_KEY}]},
          "the malformed file was replaced after the join (%r)" % (file(),))
    h.down()

    h.case("unreadable storage: Join & save refused before typing; Join once works")
    sh = boot()
    import zeniba_volumes as zv

    real = zv.public_available
    zv.public_available = lambda: False
    try:
        scan(sh)
        pick(sh, GUEST)
        choose(sh, 1)
        check(sh.mode == "wifinet" and "Cannot save now" in screen_text() and kb() is None,
              "refused with the reason (%r)" % (screen_text(),))
    finally:
        zv.public_available = real
    h.down()


def case_failures():
    h.case("wrong password: failure distinct from saving, nothing saved, no fallback, rejoin on A")
    sh = boot()
    before = raw_file()
    scan(sh)
    pick(sh, GUEST)
    choose(sh, 1)
    type_text(sh, WRONG)
    done(sh)
    press(sh, A)
    run(sh, 600)
    shot("wifi-failed")
    check("Not connected." in screen_text() and "password may be wrong" in screen_text()
          and "Nothing saved." in screen_text(), "says the join failed and nothing was saved (%r)" % (screen_text(),))
    check(raw_file() == before, "nothing written")
    acts = [a[0] for a in P().JOIN.actions]
    check(acts == ["Try again", "Rejoin lab-net", "Done"], "try again, rejoin the old network, done (%r)" % (acts,))
    n = len(JOINS)
    run(sh, 70000)
    check(len(JOINS) == n and link(sh) == "failed", "nothing joins by itself in 70 s (%r %r)" % (JOINS, link(sh)))
    press(sh, A)
    check(sh.mode == "wifikb" and len(kb()) == 0, "Try again: an empty password keyboard")
    press(sh, HOME)
    check(sh.mode == "wifinet", "HOME on an empty keyboard goes back to the choice")
    press(sh, C)
    press(sh, C)
    page(sh)
    h.down()

    h.case("rejoin: the old saved network on A after a failure")
    sh = boot()
    scan(sh)
    pick(sh, GUEST)
    choose(sh, 0)
    type_text(sh, WRONG)
    done(sh)
    press(sh, A)
    run(sh, 600)
    press(sh, DOWN)
    press(sh, A)
    run(sh, 600)
    check(link(sh) == "up" and W_().status()["ssid"] == LAB and "Connected." in screen_text(),
          "rejoined lab-net (%r)" % (screen_text(),))
    h.down()

    h.case("connected but not saved: reported apart from a failed join")
    sh = boot()
    before = raw_file()
    scan(sh)
    pick(sh, GUEST)
    choose(sh, 1)
    type_text(sh, GUEST_KEY)
    done(sh)
    press(sh, A)
    w = W_()
    real = w._commit

    def broken(rec):
        raise OSError(5)

    w._commit = broken
    try:
        run(sh, 600)
    finally:
        w._commit = real
    shot("wifi-not-saved")
    check("Connected, but NOT saved" in band(DANGER) and link(sh) == "up" and W_().status()["ssid"] == GUEST,
          "connected, and the band says it was not saved (%r)" % (band(DANGER),))
    check(raw_file() == before and [a[0] for a in P().JOIN.actions] == ["Done"], "file unchanged, no retry")
    h.down()

    h.case("cancel: a join that does not answer; the panel stays lit until it ends")
    sh = boot()
    sh.set_auto_blank(1000)
    scan(sh)
    pick(sh, SLOW)
    choose(sh, 0)
    press(sh, A)
    run(sh, 3000)
    check(sh.mode == "wifijoin" and not sh.blanked and strip() == [("B", "CANCEL"), ("C", "BACK")],
          "no auto blank while it joins (%r)" % (strip(),))
    press(sh, B)
    shot("wifi-cancelled")
    check("Join cancelled. Wi-Fi is off." in screen_text() and link(sh) == "off", "cancelled, off (%r)"
          % (screen_text(),))
    n = len(JOINS)
    run(sh, 3000)
    check(sh.blanked, "the panel may blank once the join ended")
    run(sh, 60000)
    check(len(JOINS) == n, "no fallback join (%r)" % (JOINS,))
    h.down()


def case_open_profile():
    h.case("open saved network: no password to change; never turned into a secured one")
    sh = boot(wifi=record(LAB, (LAB, LAB_KEY), (CAFE, "")))
    page(sh)
    row(sh, CAFE)
    press(sh, A)
    shot("wifi-open-network")
    labels = [r[1] for r in P().PROF.rows(sh)]
    check(sh.mode == "wifiprof" and labels == ["Connect", "Forget"] and "Change password" not in texts()
          and "Open" in screen_text(), "an open network offers no password change (%r %r)" % (labels, texts()))
    press(sh, DOWN)
    press(sh, A)
    check(sh.mode == "wifiask" and "FORGET?" in screen_text(), "the second row is Forget (%r)" % (screen_text(),))
    press(sh, B)
    check([n["key"] for n in file()["networks"] if n["ssid"] == CAFE] == [""], "still open in the file")
    press(sh, C)
    # Secured when the keyboard opened, open when Done is pressed: no key.
    row(sh, LAB)
    press(sh, A)
    press(sh, DOWN)
    press(sh, A)
    check(sh.mode == "wifikb", "Change password on the secured lab-net")
    W_().edit(LAB, key="")
    type_text(sh, NEWKEY)
    done(sh)
    check(sh.mode == "wifiprof" and "Not changed: it is not saved as a secured network." in screen_text(),
          "refused when the network became open meanwhile (%r)" % (screen_text(),))
    check([n["key"] for n in file()["networks"] if n["ssid"] == LAB] == [""],
          "an open network is never given a key (%r)" % (file(),))
    clean(sh, "open network")
    h.down()


def case_left_join():
    h.case("left while joining: C keeps following the join; its not-saved result shows once on the page")
    sh = boot()
    scan(sh)
    pick(sh, GUEST)
    choose(sh, 1)
    type_text(sh, GUEST_KEY)
    done(sh)
    press(sh, A)
    check(sh.mode == "wifijoin" and P().JOIN.result is None, "joining")
    press(sh, C)
    check(sh.mode == "wifi" and link(sh) == "joining", "C: the page, the join goes on (%r)" % (link(sh),))
    w = W_()
    real = w._commit

    def broken(rec):
        raise OSError(5)

    w._commit = broken
    try:
        run(sh, 600)
    finally:
        w._commit = real
    shot("wifi-left-not-saved")
    check(sh.mode == "wifi" and "Connected, but NOT saved" in band(DANGER),
          "the page shows the result it missed (%r)" % (texts(),))
    check(link(sh) == "up" and W_().status()["ssid"] == GUEST and JOINS == [LAB, GUEST],
          "no other network change (%r)" % (JOINS,))
    press(sh, DOWN)
    press(sh, UP)
    redraw(sh)
    check("NOT saved" not in screen_text() and not P().JOIN.unseen, "shown once (%r)" % (texts(),))
    clean(sh, "left join")
    h.down()

    h.case("left while joining: HOME, the join fails away; the page shows the failure once; nothing else joins")
    sh = boot()
    scan(sh)
    pick(sh, GUEST)
    choose(sh, 0)
    type_text(sh, WRONG)
    done(sh)
    press(sh, A)
    press(sh, HOME)
    check(sh.mode == "launcher", "HOME: the launcher")
    run(sh, 600)
    check(link(sh) == "failed" and P().JOIN.unseen, "the failure arrived while away (%r)" % (link(sh),))
    n = len(JOINS)
    page(sh)
    check("Not connected." in band(DANGER) and "refused the join" in band(DANGER),
          "the page shows it on return (%r)" % (texts(),))
    press(sh, C)
    page(sh)
    check("Not connected." not in screen_text(), "and only once (%r)" % (texts(),))
    run(sh, 5000)
    check(len(JOINS) == n and link(sh) == "failed", "no fallback join (%r)" % (JOINS,))
    clean(sh, "left failure")
    h.down()

    h.case("left while joining: back while it still runs opens the join, where B cancels")
    sh = boot()
    scan(sh)
    pick(sh, SLOW)
    choose(sh, 0)
    press(sh, A)
    press(sh, HOME)
    run(sh, 2000)
    page_ok = shellkit.open_setting(sh, "Wi-Fi")
    check(page_ok and sh.mode == "wifijoin" and P().JOIN.result is None and strip()[0] == ("B", "CANCEL"),
          "Settings > Wi-Fi returns to the running join (%r)" % (sh.mode,))
    press(sh, B)
    check("Join cancelled. Wi-Fi is off." in screen_text() and link(sh) == "off", "cancelled (%r)"
          % (screen_text(),))
    press(sh, C)
    check("Join cancelled" not in screen_text(), "seen on its own screen, so not again on the page")
    h.down()


def case_stale():
    h.case("stale list: a key on rows that changed since the frame does nothing and redraws")
    sh = boot(wifi=record(LAB, (LAB, LAB_KEY), (HOMENET, HOME_KEY)))
    page(sh)
    row(sh, HOMENET)
    W_().forget_network(HOMENET)
    press(sh, A)
    check(sh.mode == "wifi" and "The list changed. Check and press A again." in screen_text(),
          "a forgotten network is not opened (%r %r)" % (sh.mode, texts()))
    check(focus() is not None and focus()[0] == ">Join a network", "the selection stays in the list (%r)" % (focus(),))
    sh.wifi.save(HOMENET, HOME_KEY, select=False)
    press(sh, A)
    check(sh.mode == "wifi" and focus()[0] == ">Join a network",
          "a row added above: no action, still on Join a network (%r)" % (focus(),))
    press(sh, A)
    check(sh.mode == "wifiscan", "the next A acts on what is shown")
    press(sh, C)
    # The network screen: its rows change when lab-net becomes open.
    run(sh, 50)
    row(sh, LAB)
    press(sh, A)
    press(sh, DOWN)
    press(sh, DOWN)
    check(focus() == [">Forget"], "on Forget (%r)" % (focus(),))
    W_().edit(LAB, key="")
    press(sh, A)
    check(sh.mode == "wifiprof" and focus() == [">Forget"] and "The list changed." in screen_text(),
          "no action; the selection follows Forget (%r %r)" % (focus(), texts()))
    press(sh, A)
    check(sh.mode == "wifiask" and "FORGET?" in screen_text(), "then A forgets (%r)" % (screen_text(),))
    press(sh, B)
    clean(sh, "stale")
    h.down()


def case_interrupt():
    h.case("interruption: the transfers that would end are named and checked again on A")
    sh = boot()
    live = [1]
    sh.svc.live_transfers = lambda: live[0]
    scan(sh)
    pick(sh, CAFE)
    choose(sh, 0)
    check("Leaves lab-net. 1 transfer will end." in screen_text(), "one transfer named (%r)" % (screen_text(),))
    live[0] = 2
    press(sh, A)
    check(sh.mode == "wifiask" and "Changed since you looked" in screen_text() and "2 transfers will end."
          in screen_text() and JOINS == [LAB], "more would end now: asked again (%r)" % (screen_text(),))
    shot("wifi-confirm-changed")
    press(sh, A)
    check(sh.mode == "wifijoin" and JOINS[-1] == CAFE, "the second A goes ahead")
    h.down()

    h.case("interruption: nothing live and no transfer: no question")
    sh = boot(wifi=None)
    scan(sh)
    pick(sh, CAFE)
    choose(sh, 0)
    check(sh.mode == "wifijoin", "joins at once (%r)" % sh.mode)
    h.down()


def case_profiles():
    h.case("saved network: connect, change password, forget; off keeps the networks")
    two = record(LAB, (LAB, LAB_KEY), (HOMENET, HOME_KEY))
    sh = boot(wifi=two)
    page(sh)
    row(sh, HOMENET)
    press(sh, A)
    check(sh.mode == "wifiprof", "A opens the network")
    shot("wifi-network")
    check(focus() == [">Connect"] and "Secured" in screen_text(), "Connect first (%r)" % (focus(),))
    press(sh, A)
    check(sh.mode == "wifiask" and "Leaves lab-net." in screen_text(), "asks before leaving lab-net")
    press(sh, A)
    run(sh, 500)
    st = W_().status()
    check(st["ssid"] == HOMENET and st["selected"] == HOMENET and file()["selected"] == HOMENET,
          "joined and selected (%r)" % (st,))
    press(sh, C)
    check(sh.mode == "wifi", "C from the result goes back to the page")
    # Change password: never filled in, empty refused.
    row(sh, HOMENET)
    press(sh, A)
    press(sh, DOWN)
    press(sh, A)
    check(sh.mode == "wifikb" and len(kb()) == 0, "the new password starts empty")
    done(sh)
    check("Enter the password." in screen_text(), "empty refused for a secured network")
    type_text(sh, NEWKEY)
    done(sh)
    check(sh.mode == "wifiprof" and "Password changed." in screen_text(), "changed (%r)" % (screen_text(),))
    check([n["key"] for n in file()["networks"] if n["ssid"] == HOMENET] == [NEWKEY], "in the file")
    check(link(sh) == "up", "the link stays up")
    # Forget the live one: Wi-Fi goes off.
    press(sh, DOWN)
    press(sh, A)
    check(sh.mode == "wifiask" and "Wi-Fi goes off." in screen_text() and "Leaves home-net." in screen_text(),
          "forget the live network asks (%r)" % (screen_text(),))
    shot("wifi-forget")
    press(sh, A)
    check(sh.mode == "wifi" and link(sh) == "off" and [n["ssid"] for n in file()["networks"]] == [LAB],
          "forgotten and off (%r)" % (file(),))
    # Forget one that is not in use: no interruption text.
    sh.wifi.save(HOMENET, HOME_KEY, select=False)
    run(sh, 50)  # the page notices the new row and redraws
    row(sh, HOMENET)
    press(sh, A)
    press(sh, DOWN)
    press(sh, DOWN)
    press(sh, A)
    check("Wi-Fi goes off." not in screen_text() and "will end" not in screen_text(), "nothing ends (%r)"
          % (screen_text(),))
    press(sh, A)
    check([n["ssid"] for n in file()["networks"]] == [LAB], "forgotten")
    clean(sh, "profiles")
    h.down()

    h.case("off: disconnects and keeps the networks; nothing rejoins")
    sh = boot()
    page(sh)
    row(sh, "Wi-Fi off")
    press(sh, A)
    check(sh.mode == "wifiask" and "Leaves lab-net." in screen_text(), "asks (%r)" % (screen_text(),))
    press(sh, A)
    check(link(sh) == "off" and file() == {"v": 1, "selected": None, "networks": [{"ssid": LAB, "key": LAB_KEY}]},
          "off, lab-net kept (%r)" % (file(),))
    check("Wi-Fi off. Saved networks kept." in screen_text(), "the page says so")
    n = len(JOINS)
    run(sh, 70000)
    check(len(JOINS) == n, "nothing rejoins (%r)" % (JOINS,))
    rows = [r[1] for r in sh.screens["wifi"][0].rows(sh)]
    check("Reconnect" not in rows and "Wi-Fi off" not in rows, "neither row while off (%r)" % (rows,))
    row(sh, LAB)
    press(sh, A)
    press(sh, A)
    run(sh, 500)
    check(link(sh) == "up" and file()["selected"] == LAB, "Connect turns it on again")
    page(sh)
    row(sh, "Reconnect")
    press(sh, A)
    press(sh, A)
    run(sh, 500)
    check(link(sh) == "up" and JOINS[-1] == LAB, "Reconnect joins the saved choice again")
    h.down()


def case_hidden():
    h.case("hidden network: typed name, security chosen, joined by that name")
    sh = boot()
    page(sh)
    row(sh, "Hidden network")
    press(sh, A)
    check(sh.mode == "wifikb" and len(kb()) == 0 and not kb().hidden, "the name keyboard, empty, shown")
    done(sh)
    check("Enter the network name." in screen_text(), "an empty name is refused")
    type_text(sh, HIDDEN)
    done(sh)
    check(sh.mode == "wifinet" and "SECURITY" in texts(), "then the security (%r)" % (texts(),))
    shot("wifi-security")
    press(sh, A)
    check("Secured, 2.4 GHz" in screen_text(), "secured chosen")
    press(sh, C)
    check("SECURITY" in texts(), "C goes back to the security")
    press(sh, DOWN)
    press(sh, A)
    check("Open, 2.4 GHz" in screen_text(), "open chosen")
    press(sh, C)
    press(sh, A)
    choose(sh, 0)
    check(sh.mode == "wifikb" and kb().hidden, "a secured network asks for the password")
    type_text(sh, HIDDEN_KEY)
    done(sh)
    press(sh, A)
    run(sh, 500)
    check(link(sh) == "up" and W_().status()["ssid"] == HIDDEN and JOINS[-1] == HIDDEN, "joined hid-net")
    clean(sh, "hidden")
    h.down()

    h.case("hidden network: a name that is saved opens that network")
    sh = boot()
    page(sh)
    row(sh, "Hidden network")
    press(sh, A)
    type_text(sh, LAB)
    done(sh)
    check(sh.mode == "wifiprof" and "Already saved." in screen_text(), "the saved network opens")
    h.down()


def case_keyboard():
    h.case("keyboard: wiped on a takeover, kept over an auto blank, held navigation repeats")
    sh = boot()
    scan(sh)
    pick(sh, GUEST)
    choose(sh, 0)
    type_text(sh, "abc")
    k = kb()
    sh.set_auto_blank(1000)
    run(sh, 1500)
    check(sh.blanked and sh.mode == "wifikb" and len(k) == 3, "blanked, the text kept")
    press(sh, A)
    check(not sh.blanked and sh.mode == "wifikb" and len(k) == 3 and kb() is k, "the wake press only lights it")
    sh.set_auto_blank(0)
    col = k.col
    board._hold(C, 1000)
    run(sh, 1100)
    check((k.col - col) % 13 >= 4, "a held C repeats (%r to %r)" % (col, k.col))
    while kb().at() != "a" and kb().row != 0:
        press(sh, UP, 1)
    board._hold(B, 1000)
    run(sh, 1100)
    check(len(k) == 4, "a held B types once (%r)" % len(k))
    sh.open_launcher("taken over")
    run(sh, 10)
    check(k._n == 0 and bytes(k._buf) == bytes(len(k._buf)) and P().KB.kb is None and P().FLOW[0] is None,
          "a takeover wipes the buffer and drops the flow")
    h.down()

    h.case("keyboard: a screen error and HOME wipe it too")
    sh = boot()
    page(sh)
    row(sh, "Hidden network")
    press(sh, A)
    type_text(sh, "xy")
    k = kb()
    real = k.draw
    k.draw = lambda s: 1 // 0
    redraw(sh)
    check(sh.mode == "launcher" and k._n == 0 and P().KB.kb is None, "an error: wiped")
    k.draw = real
    page(sh)
    row(sh, "Hidden network")
    press(sh, A)
    type_text(sh, "xy")
    k = kb()
    press(sh, HOME)
    check(sh.mode == "wifikb" and k.state == 1, "HOME after typing asks first")
    press(sh, B)
    check(sh.mode == "wifi" and k._n == 0 and P().KB.kb is None, "discard: wiped, back on the page")
    h.down()


def case_repeat():
    h.case("repeat: a held DOWN walks the page and the list; A and B never repeat")
    sh = boot(wifi=FOUR)
    page(sh)
    scr = sh.screens["wifi"][0]
    board._hold(DOWN, 900)
    run(sh, 1000)
    check(scr.sel >= 3, "the page's selection moved on its own (%r)" % scr.sel)
    s = scan(sh)
    board._hold(DOWN, 900)
    run(sh, 1000)
    check(s.sel >= 3, "so did the list's (%r)" % s.sel)
    press(sh, C)
    check(sh.screens["wifi"][0].repeat == 0x03 and sh.screens["wifiscan"][0].repeat == 0x03,
          "only UP and DOWN repeat on the lists")
    h.down()


def case_no_service():
    h.case("no network service: the page draws and says so; a scan still works")
    real = dev.Port

    class Broken(WifiPort):
        def __init__(self):
            raise OSError(5)

    dev.Port = Broken
    try:
        sh = boot()
    finally:
        dev.Port = real
    check(sh.svc is None, "the service did not start")
    s = scan(sh)
    pick(sh, CAFE)
    choose(sh, 0)
    check(sh.mode == "wifinet" and "network service is off" in screen_text(), "join refused with the reason (%r)"
          % (screen_text(),))
    h.down()


case_attach()
case_scan()
case_scan_exits()
case_names()
case_join_once()
case_join_save()
case_full()
case_malformed()
case_failures()
case_interrupt()
case_profiles()
case_open_profile()
case_left_join()
case_stale()
case_hidden()
case_keyboard()
case_repeat()
case_no_service()
check(len(SEEN) == len(set(SEEN)), "every shot has its own name")
h.finish("wifi")

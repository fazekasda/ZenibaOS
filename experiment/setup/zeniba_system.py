# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS SET10: the System page of Settings (docs/system-page.md).
# zeniba_prefs has the shell attach it on an ordinary boot, at order 90, the
# last page. Recovery and USB disk mode never run it.
#
#   Device        the board, the ZenibaOS image and the firmware build, as
#                 os.uname() reports what the image was built with.
#   Storage       the app volume (public FAT) and the settings volume
#                 (private littlefs): state, free and total.
#   Network       the live network beside the saved choice, signal, address,
#                 why a join failed, live transfers, the clock and the CA.
#   Reset display        zeniba_display.reset(sh).
#   Reset preferences    every page's reset(sh) and the boot selection
#                 (None, None). Wi-Fi networks, apps, files, the RTC and
#                 ca.der stay; running apps keep running.
#   Forget all networks  zeniba_wifi.forget_all(confirm=True).
#
# Each reset asks first, on a coral screen that says what changes now. Only
# a fresh A acts, and it first works out the change again: if that differs
# from what was shown, it says so and acts on the next A. Every other key
# keeps everything. Log lines name pages, counts and error numbers only:
# never a network name, a key, an address or a profile field.
import os
import sys
import time

import zeniba_prefs as zp
import zeniba_settings
import zeniba_shell
import zeniba_ui as ui
import zeniba_volumes as zv

ORDER = 90  # the page's place in Settings
MODE = "system"
MODE_INFO = "sysinfo"
MODE_ASK = "sysask"
REFRESH_MS = 1000  # an info screen is drawn again this often

A = 0x10
B = 0x08
C = 0x04
UP = 0x02
DOWN = 0x01
HOME = 0x20

# The pages Reset preferences resets, in the order it resets them: the
# profile first, so apps lose it even if a later write fails.
GROUPS = (("zeniba_profile", "Profile"), ("zeniba_display", "Display"), ("zeniba_power_page", "Power"),
          ("zeniba_time_page", "Date & time"))

_diff = time.ticks_diff


def _ticks():
    return zeniba_shell._ticks()


def uname():
    return os.uname()  # fixtures replace this


def _err(e):
    """A failure as wearer text, without a path, a name or a value."""
    if isinstance(e, OSError):
        no = e.args[0] if e.args else 0
        return "volume missing" if no == 19 else "storage error %s" % no
    if isinstance(e, ValueError):
        return str(e)
    return type(e).__name__


# ---- what the badge is ----

def identity():
    """(board, chip, image, build, micropython) from os.uname(). The board
    name of a ZenibaOS image is "<board> (ZenibaOS <image>)"; machine adds
    " with <chip>". version is "<build> on <date>", where the date is the
    pinned vendor release's, not this build's, so it is left out. A part
    that is not there is ""."""
    try:
        u = uname()
        machine, version, release = str(u[4]), str(u[3]), str(u[2])
    except Exception:  # noqa: BLE001 - nothing to show, nothing to stop
        return ("", "", "", "", "")
    board, _, chip = machine.partition(" with ")
    image = ""
    i = board.find(" (ZenibaOS ")
    if i >= 0 and board.endswith(")"):
        board, image = board[:i], board[i + 11:-1]
    return (board, chip, image, version.partition(" on ")[0], release)


def _model(board):
    return board[9:] if board.startswith("Pimoroni ") else board


def size_text(n):
    if n < 1048576:
        return "%d KiB" % (n // 1024)
    n = n * 10 // 1048576
    return "%d.%d MiB" % (n // 10, n % 10)


def volume(path):
    """(free, total) in bytes. Raises OSError."""
    s = os.statvfs(path)
    return s[1] * s[4], s[1] * s[2]


def _vol_lines(name, ok, state, path):
    if not ok:
        return ["%s: %s" % (name, state)]
    try:
        free, total = volume(path)
    except Exception as e:  # noqa: BLE001
        return ["%s: mounted" % name, "Size: " + _err(e)]
    return ["%s: mounted" % name, "%s free of %s" % (size_text(free), size_text(total))]


def _status(sh):
    w = sh.wifi
    if w is None:
        return None
    try:
        st = w.status()
    except Exception as e:  # noqa: BLE001 - shown as unavailable
        sh.log("system: wifi status raised %s" % type(e).__name__)
        return None
    return st if isinstance(st, dict) else None


def _show(ssid):
    return ui.printable(ssid) if isinstance(ssid, str) else "?"


def clock_text(sh):
    try:
        st, t = sh.board.rtc()
        if st == 0 and zp.valid_time(tuple(t[:6])):
            return "RTC: %s UTC" % zp.time_text(t)[:16]
    except Exception:  # noqa: BLE001
        pass
    return "RTC: not set. HTTPS fails"


def ca_text():
    try:
        n = os.stat(zeniba_shell.TRUST_FILE)[6]
    except OSError as e:
        if e.args and e.args[0] == 2:
            return "CA: no ca.der. HTTPS fails"
        return "CA: unknown, " + _err(e)
    if n > zeniba_shell.TRUST_MAX:
        return "CA: too large, unused"
    return "CA: ca.der, %d B" % n


def info(sh, kind):
    """The lines of an info screen, each wrapped to the panel's width."""
    out = []
    if kind == 0:
        board, chip, image, build, release = identity()
        out = ["Board: " + (board or "unknown"), "Chip: " + (chip or "unknown"),
               "ZenibaOS: " + (image or "not named"), "Build: " + (build or "unknown"),
               "MicroPython " + (release or "unknown")]
    elif kind == 1:
        out = _vol_lines("Apps", zv.public_available(), "%s, %s" % zv.public_state(), zv.PUBLIC_ROOT)
        out += _vol_lines("Settings", zv.private_available(), "not mounted", zv.PRIVATE_ROOT)
        out.append("Wi-Fi file: " + zv.wifi_file_state())
    else:
        st = _status(sh)
        if st is None:
            out = ["Wi-Fi: unavailable"]
        else:
            g = st.get
            link = str(g("link"))
            out = ["Link: " + link]
            if g("ssid") is not None:
                out.append("On %s (%s)" % (_show(g("ssid")), {"once": "once only", "trial": "trying"}.get(
                    g("source"), "saved")))
            elif g("target") is not None:
                out.append("Target: " + _show(g("target")))
            sel = g("selected")
            out.append("Saved choice: " + ("none" if sel is None else _show(sel)))
            if g("settings") not in ("ok", "absent"):
                out.append("Saved file: %s" % g("settings"))
            if link == "up":
                rssi, ip = g("rssi"), g("ip")
                out.append("Signal: " + ("unknown" if rssi is None else "%s dBm" % rssi))
                out.append("IP: " + ("unknown" if ip is None else str(ip)))
            if g("failure"):
                out.append("Failed: " + (g("hint") or str(g("failure"))))
            out.append("Transfers: %s" % g("transfers"))
        out.append(clock_text(sh))
        tp = _mod(sh, "zeniba_time_page")
        if tp is not None:
            out.append("Auto sync: " + ("on" if tp.PREFS.get("auto") else "off"))
        out.append(ca_text())
    lines = []
    for s in out:
        # A build name breaks after a hyphen; what still does not fit wraps.
        line = ""
        for part in ui.printable(s).replace("-", "-\n").split("\n"):
            if line and len(line) + len(part) > ui.COLS:
                lines.append(line)
                line = ""
            line += part
        lines += ui.wrap(line)
    return lines


# ---- the three resets ----

def _mod(sh, name):
    return sys.modules.get(name) if name in sh.extensions else None


def _changed(prefs):
    d = prefs.defaults()
    return [k for k in sorted(d) if prefs.values[k] != d[k]]


def impact(sh, kind):
    """(lead, snapshot, refusal) for the reset kind (3, 4 or 5) now. A
    refusal is the reason it cannot or need not run; the snapshot is what
    the wearer is shown and must still hold when A acts."""
    if kind == 3:
        zd = _mod(sh, "zeniba_display")
        if zd is None:
            return None, None, "No Display page in this image."
        ch = _changed(zd.PREFS)
        if not ch:
            return None, None, "Display is at its defaults. Nothing changed."
        return "Brightness 3/5, auto off, no dim, no screen off, awake on USB, motion on.", tuple(ch), None
    if kind == 4:
        names = []
        shared = False
        for name, label in GROUPS:
            m = _mod(sh, name)
            if m is not None and _changed(m.PREFS):
                names.append(label)
                shared = shared or (name == "zeniba_profile" and m.PREFS.get("s"))
        s = zeniba_settings.current()
        if s["foreground"] is not None or s["worker"] is not None:
            names.append("Boot apps")
        if not names:
            return None, None, "Every preference is at its default. Nothing changed."
        return ("Defaults for " + ", ".join(names) + "." + (" Apps lose the profile now." if shared else ""),
                (tuple(names), shared), None)
    w = sh.wifi
    if w is None:
        return None, None, "No Wi-Fi settings in this image."
    summ = w.load()
    state = summ["state"]
    if state in ("unavailable", "unreadable"):
        return None, None, "Wi-Fi file %s. Not changed." % state
    st = _status(sh) or {}
    t = st.get("trial")
    if t and t.get("phase") == "joining":
        return None, None, "A join is running. Cancel it on the Wi-Fi page first."
    names = [n["ssid"] for n in summ["networks"]]
    if state == "malformed":
        lead = "The Wi-Fi file is malformed. It becomes an empty list."
    elif names:
        lead = "Forgets %d saved network%s and passwords." % (len(names), "" if len(names) == 1 else "s")
    else:
        return None, None, "No saved networks. Nothing changed."
    link = st.get("link")
    live = st.get("ssid") if link == "up" else st.get("target")
    n = 0
    if live is not None and live in names:
        n = st.get("transfers") or 0
        if n:
            lead += " %d transfer%s will end." % (n, "" if n == 1 else "s")
        lead += (" Leaves %s." if link == "up" else " Stops joining %s.") % _show(live)
    return lead, (state, tuple(names), link, live, n), None


def reset_display(sh):
    try:
        _mod(sh, "zeniba_display").reset(sh)
    except Exception as e:  # noqa: BLE001
        sh.log("system: display not reset: %s" % _err(e))
        return False, "Not reset: %s. Nothing changed." % _err(e)
    sh.log("system: display reset")
    return True, "Display reset."


def reset_all(sh):
    """Every page's reset(sh), then the boot selection. One failure does
    not stop the others; the message names what was and was not reset."""
    done, bad = [], []
    for name, label in GROUPS:
        m = _mod(sh, name)
        if m is None:
            continue
        try:
            m.reset(sh)
            done.append(label)
        except Exception as e:  # noqa: BLE001
            bad.append((label, _err(e)))
    try:
        zp.save_selection(None, None)
        done.append("Boot apps")
    except Exception as e:  # noqa: BLE001
        bad.append(("Boot apps", _err(e)))
    failed = ", ".join("%s (%s)" % b for b in bad)
    sh.log("system: preferences reset: %s; failed: %s" % (", ".join(done) or "none", failed or "none"))
    if not bad:
        return True, "Preferences reset. Wi-Fi, apps and files kept."
    if done:
        return False, "NOT reset: %s. The rest was reset." % failed
    if len(set(b[1] for b in bad)) == 1:
        return False, "Nothing reset: %s." % bad[0][1]
    return False, "Nothing reset: %s." % failed


def forget_all(sh):
    w = sh.wifi
    before = len(w.current()["networks"])
    try:
        r = w.forget_all(confirm=True)
    except Exception as e:  # noqa: BLE001
        after = w.load()
        sh.log("system: forget all failed: %s" % _err(e))
        if after["state"] == "ok" and not after["networks"]:
            return False, "Forgotten, but leaving the network failed: %s." % _err(e)
        return False, "Not forgotten: %s. Nothing changed." % _err(e)
    n = r["interrupted"]
    sh.log("system: forgot all networks (%d saved, disconnected %r, %d transfers ended)"
           % (before, r["disconnected"], n))
    return True, "All networks forgotten." + (" Wi-Fi is off." if r["disconnected"] else "") + (
        " %d transfer%s ended." % (n, "" if n == 1 else "s") if n else "")


# ---- screens ----

# (label, detail) of each row; the first three open an info screen, the
# others ask.
ROWS = (("Device", "Board, ZenibaOS image and firmware build."),
        ("Storage", "Free and total space of the app and settings volumes."),
        ("Network", "Live and saved network, signal, IP, clock, CA."),
        ("Reset display", "Display settings only. Asks first."),
        ("Reset preferences", "Every page back to defaults. Keeps Wi-Fi, apps, files."),
        ("Forget all networks", "Removes every saved network and password. Asks first."))
TITLES = ("DEVICE", "STORAGE", "NETWORK", "RESET DISPLAY?", "RESET PREFERENCES?", "FORGET ALL NETWORKS?")
KEEPS = ("Other settings, Wi-Fi and apps are kept.",
         "Kept: Wi-Fi, apps, files, clock time, ca.der. Apps keep running.",
         "Kept: apps, files and every other setting.")
ACTS = (reset_display, reset_all, forget_all)


class Page:
    repeat = UP | DOWN

    def __init__(self):
        self.sel = 0
        self.top = 0
        self.message = ""
        self.good = False

    def open(self, sh, message="", good=False):
        self.message, self.good = message, good
        sh.open_screen(MODE)

    def right(self, sh, i):
        if i == 0:
            return _model(identity()[0])
        if i == 1:
            if not zv.public_available():
                return "apps N/A"
            try:
                return size_text(volume(zv.PUBLIC_ROOT)[0]).replace(" ", "")[:-2] + " free"
            except Exception:  # noqa: BLE001
                return "?"
        if i == 2:
            st = _status(sh)
            return "N/A" if st is None else str(st.get("link"))
        return ""

    def draw(self, sh):
        ui.screen(sh, "SYSTEM", ui.position(self.sel, len(ROWS)))
        ui.status(sh, "Info and resets")
        rows = (ui.message(sh, self.message, self.good, 4) - ui.BODY_Y) // ui.ROW
        self.top = ui.window(self.sel, self.top, len(ROWS), rows)
        for i in range(self.top, min(len(ROWS), self.top + rows)):
            ui.row(sh, ui.BODY_Y + (i - self.top) * ui.ROW, ROWS[i][0], ui.clip(self.right(sh, i), 12),
                   i == self.sel)
        ui.paragraph(sh, ui.DETAIL_Y, ROWS[self.sel][1])
        ui.keys(sh, (("A", "SHOW" if self.sel < 3 else "SELECT"), ("C", "BACK")))
        sh.present()

    def key(self, sh, keys):
        if keys & HOME:
            return sh.open_launcher("")
        if keys & C:
            return zp.back(sh)
        if keys & (UP | DOWN):
            self.sel = (self.sel + (1 if keys & DOWN else -1)) % len(ROWS)
            self.message = ""
        elif keys & A:
            if self.sel < 3:
                INFO.open(sh, self.sel)
            else:
                ASK.open(sh, self.sel)


class Info:
    """Lines of facts, drawn again every REFRESH_MS. UP/DOWN scroll."""

    repeat = UP | DOWN
    SHOWN = (ui.KEYS_Y - ui.BODY_Y) // ui.LINE

    def __init__(self):
        self.kind = 0
        self.top = 0
        self.at = 0
        self.lines = []

    def open(self, sh, kind):
        self.kind, self.top = kind, 0
        sh.open_screen(MODE_INFO)

    def draw(self, sh):
        self.lines = info(sh, self.kind)
        self.at = time.ticks_add(_ticks(), REFRESH_MS)
        n = len(self.lines)
        self.top = max(0, min(self.top, n - self.SHOWN))
        more = n > self.SHOWN
        ui.screen(sh, TITLES[self.kind], "%d-%d/%d" % (self.top + 1, min(n, self.top + self.SHOWN), n)
                  if more else "")
        for i, s in enumerate(self.lines[self.top:self.top + self.SHOWN]):
            sh.text(ui.X, ui.BODY_Y + i * ui.LINE, s, ui.TEXT)
        ui.status(sh, "Up/Down: more" if more else "Read now", "live" if self.kind == 2 else "")
        ui.keys(sh, (("C", "BACK"),))
        sh.present()

    def key(self, sh, keys):
        if keys & HOME:
            return sh.open_launcher("")
        if keys & (B | C):
            return PAGE.open(sh)
        if keys & (UP | DOWN):
            self.top += 1 if keys & DOWN else -1

    def step(self, sh):
        if sh.mode == MODE_INFO and _diff(_ticks(), self.at) >= 0:
            sh.dirty = True


class Ask:
    """A reset's question. Only a fresh A acts, after checking that what it
    would change is still what is shown; every other key keeps all."""

    awake = True

    def __init__(self):
        self.kind = 3
        self.lead = ""
        self.snap = None
        self.message = ""

    def open(self, sh, kind):
        lead, snap, refusal = impact(sh, kind)
        if refusal:
            return PAGE.open(sh, refusal, refusal.endswith("Nothing changed."))
        self.kind, self.lead, self.snap, self.message = kind, lead, snap, ""
        sh.open_screen(MODE_ASK)

    def draw(self, sh):
        ui.screen(sh, TITLES[self.kind], rail=ui.DANGER)
        y = ui.paragraph(sh, ui.BODY_Y, self.lead, ui.TEXT, 4)
        ui.paragraph(sh, y + 3, KEEPS[self.kind - 3], rows=3)
        ui.message(sh, self.message, False, 2, ui.KEYS_Y - 1)
        ui.keys(sh, (("A", "FORGET" if self.kind == 5 else "RESET"), ("B", "KEEP"), ("C", "KEEP")), danger="A")
        sh.present()

    def key(self, sh, keys):
        if keys & HOME:
            return sh.open_launcher("")
        if sh.repeating:
            return
        if keys != A:
            return PAGE.open(sh, "Kept. Nothing changed.", True)
        lead, snap, refusal = impact(sh, self.kind)
        if refusal:
            return PAGE.open(sh, refusal, refusal.endswith("Nothing changed."))
        if snap != self.snap:
            self.lead, self.snap = lead, snap
            self.message = "Changed since you looked. Check and press A again."
            return
        good, message = ACTS[self.kind - 3](sh)
        PAGE.open(sh, message, good)


PAGE = Page()
INFO = Info()
ASK = Ask()


def _open(sh, keys):
    PAGE.sel = PAGE.top = 0
    PAGE.open(sh)


def _detail(sh):
    board, _chip, image, _build, _rel = identity()
    return "%s, ZenibaOS %s" % (_model(board) or "board unknown", image or "unnamed")


def attach(sh):
    sh.add_screen(MODE, PAGE)
    sh.add_screen(MODE_INFO, INFO)
    sh.add_screen(MODE_ASK, ASK)
    zp.add_page(sh, ORDER, "System", _open, _detail)
    sh.on("step", lambda: INFO.step(sh))

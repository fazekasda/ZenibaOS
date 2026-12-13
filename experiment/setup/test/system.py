# SPDX-License-Identifier: Apache-2.0
#
# SET10 fixture: the System page of Settings (docs/system-page.md) on the
# U03 image's modules, with every other settings page attached: the device,
# storage and network facts, Reset display, Reset preferences and Forget all
# networks. The apps are real packages run by the loader in both slots; the
# radio is the shell fixtures' stand-in on the virtual clock. Every network
# name, key and profile value here is synthetic.
#
#   micropython -X heapsize=96M system.py <src> <fakes> <volumes test dir>
#
# Prints "system: ok". With ZENIBA_SHOTS set it also prints the draw calls
# of each named frame, one "SHOT" line each, for the preview.
import json
import os
import sys

import shellkit
from shellkit import (A, B, BASE, C, DOWN, FG, HOME, UP, WK, board, check, dev, h, press, rp2, run,  # noqa: F401
                      select, shell, volume, z)

shellkit.EXTRA = shellkit.EXTRA + ("zeniba_wifiscan", "zeniba_prefs", "zeniba_files", "zeniba_display",
                                   "zeniba_device", "zeniba_keyboard", "zeniba_wifi_page", "zeniba_power_page",
                                   "zeniba_time_page", "zeniba_profile", "zeniba_system")
SHOTS = os.getenv("ZENIBA_SHOTS")
FILE = "/zeniba/device.json"
W, H = 160, 120
PANEL, FOCUS, DANGER = 0x116C, 0x47BD, 0xFBAD
SETTINGS = ["Wi-Fi", "Display", "Power", "Date & time", "Profile", "Boot apps", "System"]
LAB, LAB_KEY = "lab-net", "synthetic-key-1"
HOMENET, HOME_KEY = "home-net", "synthetic-home-key"
NAME = "Ada Q. Example"
IP = "192.168.4.20"
SECRETS = (LAB, HOMENET, LAB_KEY, HOME_KEY, NAME, IP)
UNAME = ("rp2", "rp2", "1.29.0", "bw-1.29.0-gc-zenibaos-v1-candidate on 2026-09-23",
         "Pimoroni Tufty 2350 (ZenibaOS V1 candidate) with RP2350")
EV_WEARER = 0x4220

FG_APP = b"""OUT = []


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    if kind == 0x4220:
        import zeniba_wearer as w
        OUT.append((arg, w.shared(), w.get("name")))
    elif kind == 0x4201:
        OUT.append(("buttons", arg))
"""
WK_APP = FG_APP.replace(b"    elif kind == 0x4201:\n        OUT.append((\"buttons\", arg))\n", b"")
APPS = dict(BASE)
APPS.update({
    "apps/wear/main.py": FG_APP,
    "apps/wearwk/app.json": b'{"worker": "worker.py"}',
    "apps/wearwk/worker.py": WK_APP,
    "assets/notes.txt": b"the wearer's own file",
    "ca.der": b"\x30\x82" + b"\x01" * 600,
})
TWO = json.dumps({"v": 1, "selected": LAB, "networks": [{"ssid": LAB, "key": LAB_KEY},
                                                        {"ssid": HOMENET, "key": HOME_KEY}]}).encode()
FULL = {"v": 1, "future": {"x": 1},
        "display": {"level": 96, "dim": 15, "off": 60, "usb": False, "auto": True, "cal": [100, 9000]},
        "power": {"psave": True, "rear": 2},
        "time": {"off": 60, "h24": False, "auto": True, "conf": 5, "sum": 3, "last": 7},
        "profile": {"n": NAME, "o": "", "c": "", "d": "", "s": True}}


# ---- the radio: the shellkit Port with a signal and an address ----

dev.Port.rssi = lambda self: -48
dev.Port.ip = lambda self: IP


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


def texts():
    return [o[3] for o in board._state["shown"] if o[0] == "text"]


def text():
    return " ".join(texts())


def band(color):
    """The text drawn on a message band of color, joined."""
    ops = board._state["shown"]
    fills = [box(o) for o in ops if o[0] == "fill" and o[5] == color and o[3] == W and 20 < o[2] < 109]
    return " ".join(o[3] for o in ops if o[0] == "text" and [f for f in fills if inside(box(o), f)])


def shot(name):
    bad = faults(board._state["shown"])
    check(not bad, "%s: inside the panel, 26 columns, no overlap, readable (%r)" % (name, bad[:2]))
    if SHOTS:
        for o in board._state["shown"]:
            if o[0] == "fill":
                print("SHOT F %d %d %d %d %d" % o[1:])
            else:
                print("SHOT T %d %d %d %d %s" % (o[1], o[2], o[4], o[5], o[3]))
        print("SHOT P " + name)


# ---- the badge ----

def S():
    return sys.modules["zeniba_system"]


def store(rec):
    try:
        os.mkdir("/zeniba")
    except OSError:
        pass
    with open(FILE, "wb") as f:
        f.write(json.dumps(rec).encode())


def stored():
    try:
        return json.loads(h.read(FILE))
    except OSError:
        return None


def raw(path):
    try:
        return h.read(path)
    except OSError:
        return None


def boot(rec=None, selection=("clock", None), wifi=TWO, files=APPS, ms=600, **state):
    volume(files, selection, wifi=wifi)
    if rec is not None:
        shellkit.boot()
        store(rec)
        h.down()
    sh = shell(**state)
    run(sh, ms)
    return sh


def to_launcher(sh):
    if sh.mode == "app":
        press(sh, HOME)
    elif sh.mode != "launcher":
        sh.open_launcher("")


def page(sh, row=0):
    to_launcher(sh)
    check(shellkit.open_setting(sh, "System") and sh.mode == "system", "System opens from Settings (%r)" % sh.mode)
    for _ in range(row):
        press(sh, DOWN)
    return sh.screens["system"][0]


def info(sh, row):
    page(sh, row)
    press(sh, A)
    check(sh.mode == "sysinfo", "A on row %d shows its facts (%r)" % (row, sh.mode))
    return sh.screens["sysinfo"][0]


def lines(sh):
    """Every line of the info screen in front, not only those in view."""
    return sh.screens["sysinfo"][0].lines


def ask(sh, row):
    scr = page(sh, row)
    press(sh, A)
    return scr


def log_clean(sh, what):
    seen = [s for s in sh.logged.lines if s.startswith("system")] + [repr(e) for e in sh.events]
    bad = [s for s in seen for v in SECRETS if v in s]
    check(not bad, "no network name, key, address or profile value in the log: %s (%r)" % (what, bad[:2]))


def out(slot):
    m = z.modules(slot)
    key = "main" if slot == FG else "worker"
    return None if m is None or key not in m else m[key].OUT


def wearer(slot):
    m = z.modules(slot)
    return None if m is None else m.get("zeniba_wearer")


def gens():
    return (z.occupant(FG), z.occupant(WK))


def resume(sh):
    if sh.mode != "app":
        sh.resume()
    run(sh, 200)


# ---- cases ----

def case_menu():
    h.case("system: the last of seven Settings pages; the launcher's summary fits; navigation")
    sh = boot()
    to_launcher(sh)
    check(select(sh, "Settings"), "Settings listed")
    detail = [s for s in texts() if s.startswith("Wi-Fi,") or s.startswith("time,")]
    check(detail == ["Wi-Fi, display, power,", "time, profile, boot, info"] and ".." not in " ".join(detail),
          "the launcher's Settings summary fits two lines uncut (%r)" % (texts(),))
    shot("launcher-settings")
    press(sh, A)
    menu = sh.screens["settings"][0]
    check([i.label for i in menu.items(sh)] == SETTINGS, "System is the seventh and last page (%r)"
          % ([i.label for i in menu.items(sh)],))
    rows = [s[1:] for s in texts() if s[:1] in "> "]
    check(rows == SETTINGS and ">Wi-Fi" in texts(), "all seven rows show at once on the menu (%r)" % (rows,))
    shot("settings-seven")
    for i in range(7):
        press(sh, DOWN if i < 6 else UP)
    rows = [s for s in texts() if s[:1] in "> "]
    check(">Boot apps" in rows and len(rows) == 7, "UP/DOWN keep every row in view (%r)" % (rows,))
    press(sh, DOWN)
    check(">System" in texts() and "Pimoroni" not in text(), "System selected, its detail below (%r)" % (texts(),))
    w0 = h.writes()
    press(sh, A)
    check(sh.mode == "system", "A opens System")
    scr = sh.screens["system"][0]
    rows = [s for s in texts() if s[:1] in "> "]
    check([r[1:] for r in rows][:6] == ["Device", "Storage", "Network", "Reset display", "Reset preferences",
                                         "Forget all networks"], "the six rows (%r)" % (rows,))
    shot("system")
    for _ in range(6):
        press(sh, DOWN)
    check(scr.sel == 0, "UP/DOWN wrap over six rows (%d)" % scr.sel)
    press(sh, UP)
    check(">Forget all networks" in texts(), "UP wraps to the last row")
    check(h.writes() == w0, "looking writes nothing")
    press(sh, C)
    check(sh.mode == "settings" and ">System" in texts(), "C goes back to its row")
    press(sh, A)
    press(sh, HOME)
    check(sh.mode == "launcher", "HOME goes to the launcher")
    log_clean(sh, "menu")
    h.down()


def case_device():
    h.case("system: device facts come from os.uname(); a malformed or missing identity still draws")
    sh = boot()
    S().uname = lambda: UNAME
    scr = info(sh, 0)
    ls = lines(sh)
    check(ls[:3] == ["Board: Pimoroni Tufty 2350", "Chip: RP2350", "ZenibaOS: V1 candidate"],
          "board, chip and image from the board name (%r)" % (ls,))
    check(ls[3:5] == ["Build: bw-1.29.0-gc-", "zenibaos-v1-candidate"],
          "the build is the image's version string, broken at a hyphen, without the vendor date (%r)" % (ls,))
    check(ls[5:] == ["MicroPython 1.29.0"] and "2026-09-23" not in " ".join(ls), "the release; no date (%r)" % (ls,))
    shot("system-device")
    press(sh, C)
    check(sh.mode == "system" and ">Device" in texts() and "Tufty 2350" in texts(),
          "C goes back; the row names the model (%r)" % (texts(),))
    for bad, want in ((lambda: 1 // 0, "Board: unknown"),
                      (lambda: ("rp2", "rp2", "1.29.0", "x", "Some board with RP2350"), "ZenibaOS: not named"),
                      (lambda: ("rp2",), "Board: unknown"),
                      (lambda: ("rp2", "rp2", "1", "v", "Tufty (ZenibaOS U03 settings"), "ZenibaOS: not named")):
        S().uname = bad
        info(sh, 0)
        check(want in lines(sh) and sh.mode == "sysinfo", "a malformed identity shows %r (%r)" % (want, lines(sh)))
        check(not faults(board._state["shown"]), "and draws within the rules")
    S().uname = lambda: UNAME
    to_launcher(sh)
    select(sh, "Settings")
    press(sh, A)
    for _ in range(6):
        press(sh, DOWN)
    check("Tufty 2350, ZenibaOS V1" in text(), "the menu's detail names the board and image (%r)" % (texts(),))
    h.down()


def case_storage():
    h.case("system: both volumes, free and total; an unmounted volume and a failed statvfs")
    sh = boot()
    info(sh, 1)
    ls = lines(sh)
    fs = os.statvfs("/system")
    free, total = fs[1] * fs[4], fs[1] * fs[2]
    want = "%s free of %s" % (S().size_text(free), S().size_text(total))
    check(ls[0] == "Apps: mounted" and ls[1] == want, "the app volume's free and total (%r, %r)" % (ls, want))
    check(ls[2] == "Settings: mounted" and "free of" in ls[3] and ls[4] == "Wi-Fi file: present",
          "the settings volume and the Wi-Fi file (%r)" % (ls,))
    check(free < total and S().size_text(1536 * 1024) == "1.5 MiB" and S().size_text(4096) == "4 KiB",
          "sizes in KiB and MiB")
    shot("system-storage")
    press(sh, C)
    row = S().size_text(free).replace(" ", "")[:-2] + " free"
    check(row in texts() and len(row) <= 12, "the row shows the app volume's free space unclipped (%r)" % (texts(),))
    info(sh, 1)
    real = S().volume
    S().volume = lambda p: (_ for _ in ()).throw(OSError(5))
    sh.dirty = True
    run(sh, 1100)
    check("Size: storage error 5" in lines(sh), "a failed statvfs is shown (%r)" % (lines(sh),))
    S().volume = real
    import zeniba_volumes as zv

    zv.release_public()
    run(sh, 1100)
    ls = lines(sh)
    check(ls[0].startswith("Apps: released") and "Wi-Fi file: unavailable" in ls,
          "a released app volume says so (%r)" % (ls,))
    press(sh, C)
    check("apps N/A" in texts(), "and the row (%r)" % (texts(),))
    h.down()


def case_network():
    h.case("system: network facts live and saved apart, signal, IP, transfers, clock and CA, refreshed")
    sh = boot(ms=1500)
    check(sh.wifi.status()["link"] == "up", "lab-net is up")
    info(sh, 2)
    ls = lines(sh)
    want = ["Link: up", "On lab-net (saved)", "Saved choice: lab-net", "Signal: -48 dBm", "IP: " + IP,
            "Transfers: 0", "RTC: 2026-12-09 12:00 UTC"]
    check(ls[:7] == want, "live, saved, signal, address, transfers, clock (%r)" % (ls,))
    check("Auto sync: off" in ls and "CA: ca.der, 602 B" in ls, "auto sync and the CA (%r)" % (ls,))
    shot("system-network")
    check(sh.screens["sysinfo"][0].top == 0 and "1-10/10" not in text(), "it fits or scrolls (%r)" % (texts(),))
    sh.svc.live_transfers = lambda: 3
    run(sh, 1100)
    check("Transfers: 3" in lines(sh), "drawn again each second (%r)" % (lines(sh),))
    sh.wifi.select(HOMENET)
    run(sh, 1100)
    check("On lab-net (saved)" in lines(sh) and "Saved choice: home-net" in lines(sh),
          "the saved choice apart from the live network (%r)" % (lines(sh),))
    real = sh.wifi.status
    sh.wifi.status = lambda: 1 // 0
    run(sh, 1100)
    check(lines(sh)[0] == "Wi-Fi: unavailable" and sh.logged.has("wifi status raised ZeroDivisionError"),
          "a status that raises: unavailable, the type in the log (%r)" % (lines(sh),))
    sh.wifi.status = lambda: "garbage"
    run(sh, 1100)
    check(sh.mode == "sysinfo" and lines(sh)[0] == "Wi-Fi: unavailable", "a malformed status is unavailable too")
    sh.wifi.status = lambda: {"link": "up", "ssid": LAB, "source": "once", "selected": HOMENET,
                              "settings": "malformed", "rssi": None, "ip": None, "transfers": 1,
                              "failure": "rejected", "hint": "The network refused the join."}
    run(sh, 1100)
    ls = lines(sh)
    check(ls[:6] == ["Link: up", "On lab-net (once only)", "Saved choice: home-net", "Saved file: malformed",
                     "Signal: unknown", "IP: unknown"], "a join-once link apart from the saved choice (%r)" % (ls,))
    check(len(ls) > 10 and "1-10/%d" % len(ls) in texts() and "Up/Down: more" in texts(),
          "more lines than fit: the position and a hint (%r)" % (texts(),))
    shot("system-network-more")
    for _ in range(5):
        press(sh, DOWN)
    check(texts()[0] == "%d-%d/%d" % (len(ls) - 9, len(ls), len(ls)) and ls[-1] in texts(),
          "DOWN scrolls to the last line and stops (%r)" % (texts(),))
    sh.wifi.status = real
    log_clean(sh, "network")
    h.down()

    h.case("system: a failed join, a malformed file, no CA, an oversized CA, an unset clock")
    files = dict(APPS)
    del files["ca.der"]
    dev.RADIO["up_after"] = None
    sh = boot(wifi=TWO, files=files, rtc_status=1, ms=600)
    sh.wifi.join_network(LAB, LAB_KEY, timeout_ms=1500)
    run(sh, 3000)
    info(sh, 2)
    ls = lines(sh)
    dev.RADIO["up_after"] = 0
    check(ls[0] == "Link: failed" and "Saved choice: lab-net" in ls and "Failed: No answer from the" in ls,
          "a failed join gives its hint beside the saved choice (%r)" % (ls,))
    check("RTC: not set. HTTPS fails" in ls and "CA: no ca.der. HTTPS fails" in ls,
          "no clock and no CA said plainly (%r)" % (ls,))
    shot("system-network-failed")
    h.down()

    files["ca.der"] = b"\x30" * 5000
    sh = boot(wifi=b"{not json", files=files)
    info(sh, 2)
    ls = lines(sh)
    check("Link: off" in ls and "Saved file: malformed" in ls and "CA: too large, unused" in ls,
          "a malformed Wi-Fi file and an oversized CA (%r)" % (ls,))
    h.down()


def case_reset_display():
    h.case("system: Reset display asks, keeps on B, C and HOME, resets on a fresh A only")
    sh = boot(rec=FULL)
    zd = sys.modules["zeniba_display"]
    check(zd.PREFS.get("level") == 96, "level 96 saved")
    before, w0 = raw(FILE), h.writes()
    ask(sh, 3)
    check(sh.mode == "sysask" and "Brightness 3/5" in text(), "A asks first (%r)" % (texts(),))
    check(board._state["shown"][1][5] == DANGER, "a coral masthead")
    shot("system-reset-display")
    for k in (B, C):
        press(sh, k)
        check(sh.mode == "system" and "Kept. Nothing changed." in text() and raw(FILE) == before
              and h.writes() == w0, "%s keeps every setting and writes nothing" % ("B" if k == B else "C"))
        press(sh, A)
    press(sh, HOME)
    check(sh.mode == "launcher" and raw(FILE) == before, "HOME keeps it too")
    ask(sh, 3)
    sh.repeating = True
    try:
        press(sh, A)
    finally:
        sh.repeating = False
    check(sh.mode == "sysask" and raw(FILE) == before, "a held A does not reset")
    sh.set_auto_blank(1000)
    run(sh, 3000)
    check(not sh.blanked, "the question keeps the panel lit")
    press(sh, A)
    rec = stored()
    check(sh.mode == "system" and "Display reset." in band(PANEL), "a fresh A resets (%r)" % (texts(),))
    check("display" not in rec and rec["power"] == FULL["power"] and rec["profile"] == FULL["profile"]
          and rec["future"] == {"x": 1}, "only the display section goes (%r)" % (rec,))
    check(sh.level == 128 and zd.PREFS.get("auto") is False, "applied at once, no reboot (%r)" % (sh.level,))
    w0 = h.writes()
    ask(sh, 3)
    check(sh.mode == "system" and "Display is at its defaults. Nothing changed." in band(PANEL) and h.writes() == w0,
          "at the defaults: no question, nothing written (%r)" % (texts(),))
    h.down()

    h.case("system: Reset display checks again; a failed write changes nothing")
    sh = boot(rec=FULL)
    zd = sys.modules["zeniba_display"]
    ask(sh, 3)
    zd.PREFS.save(level=176, auto=False, cal=None, dim=0, off=0, usb=True)
    press(sh, A)
    check(sh.mode == "sysask" and "Changed since you looked" in text() and stored()["display"]["level"] == 176,
          "a change since the question: asks again, nothing reset (%r)" % (texts(),))
    shot("system-changed")
    rp2.refuse["after"], rp2.refuse["count"] = 0, 10 ** 6
    press(sh, A)
    rp2.refuse["count"] = 0
    check(sh.mode == "system" and band(DANGER).startswith("Not reset: storage error")
          and "Nothing changed." in band(DANGER), "a failed write says so (%r)" % (texts(),))
    check(zd.PREFS.get("level") == 176 and stored()["display"]["level"] == 176, "and changed nothing")
    h.down()


def case_reset_all():
    h.case("system: Reset preferences resets every page and the boot apps, keeps Wi-Fi, apps, files, CA, RTC")
    sh = boot(rec=FULL, selection=("wear", "wearwk"))
    pp, tp, pw = sys.modules["zeniba_profile"], sys.modules["zeniba_time_page"], sys.modules["zeniba_power_page"]
    zw = sys.modules["zeniba_wifi"]
    g0 = gens()
    fw = wearer(FG)
    check(g0[0] and g0[1] and fw is not None and fw.shared(), "both apps run with the profile shared (%r)" % (g0,))
    check(zw.power_save() and board._state["lights"][0] > 0, "power saving and rear lights on")
    pub, wifi, ca, sets = h.digest(h.PUBLIC), raw("/system/wifi.json"), raw("/system/ca.der"), len(
        board._state["rtc_sets"])
    rec0 = raw(FILE)
    ask(sh, 4)
    t = text()
    check(sh.mode == "sysask" and "Profile, Display, Power, Date" in t and "Boot apps" in t
          and "Apps lose the profile now." in t, "the question names every page that changes (%r)" % (texts(),))
    check("Kept: Wi-Fi, apps, files, clock time, ca.der." in t and "Apps keep running." in t, "and what stays")
    shot("system-reset-all")
    press(sh, B)
    check(raw(FILE) == rec0 and fw.shared() and h.digest(h.PUBLIC) == pub, "B keeps all, writes nothing")
    ask(sh, 4)
    press(sh, A)
    check(sh.mode == "system" and band(PANEL) == "Preferences reset. Wi-Fi, apps and files kept.",
          "a fresh A resets (%r)" % (texts(),))
    shot("system-reset-all-done")
    check(not fw.shared(), "apps lose the profile at once, before the next step")
    check(stored() == {"v": 1, "future": {"x": 1}}, "every page's section goes; an unknown one stays (%r)"
          % (stored(),))
    sel = sys.modules["zeniba_settings"].load()
    check((sel["foreground"], sel["worker"], sel["source"]) == (None, None, "saved"),
          "the boot apps are none (%r)" % (sel,))
    check(gens() == g0 and z.phase(WK) in (2, 3) and z.phase(FG) in (2, 3),
          "running apps keep running, the same generations (%r %r)" % (gens(), g0))
    check(sh.level == 128 and not zw.power_save() and board._state["lights"][0] == 0 and tp.PREFS.get("off") == 0
          and not tp.PREFS.get("auto") and pw.PREFS.get("rear") == 0 and pp.PREFS.get("n") == "",
          "applied at once without a reboot: level, power saving, lights, time, profile")
    check(len(board._state["rtc_sets"]) == sets, "the RTC is not set")
    check(raw("/system/wifi.json") == wifi and raw("/system/ca.der") == ca and h.digest(h.PUBLIC) == pub,
          "Wi-Fi networks, ca.der, apps and files byte for byte")
    resume(sh)
    check(out(FG)[-1][:2] == (0, False) and out(WK)[-1][:2] == (0, False), "both apps get EV_WEARER 0 (%r %r)"
          % (out(FG), out(WK)))
    board._press(A)
    run(sh, 100)
    check(out(FG)[-1][0] == "buttons" and not sh.busy(), "the foreground still takes its buttons (%r)" % (out(FG),))
    to_launcher(sh)
    check(select(sh, "clock"), "the apps are still listed")
    press(sh, A)
    run(sh, 300)
    check(sh.mode == "app" and z.occupant(FG) != g0[0], "and a launch works")
    log_clean(sh, "reset all")
    w0 = h.writes()
    ask(sh, 4)
    check(sh.mode == "system" and "Every preference is at its default. Nothing changed." in band(PANEL)
          and h.writes() == w0, "at the defaults: no question, nothing written (%r)" % (texts(),))
    sh = shell()
    run(sh, 300)
    check(sh.procs[FG] is None and sh.procs[WK] is None and sh.level == 128, "the next boot starts no app")
    h.down()

    h.case("system: Reset preferences reports a partial failure precisely; profile revoked even then")
    sh = boot(rec=FULL, selection=("wear", "wearwk"))
    pw = sys.modules["zeniba_power_page"]
    fw = wearer(FG)
    real = pw.reset
    pw.reset = lambda sh: (_ for _ in ()).throw(OSError(5))
    try:
        ask(sh, 4)
        press(sh, A)
    finally:
        pw.reset = real
    msg = band(DANGER)
    check(msg == "NOT reset: Power (storage error 5). The rest was reset.",
          "the band names what was and was not reset (%r)" % (msg,))
    shot("system-reset-partial")
    rec = stored()
    check(rec["power"] == FULL["power"] and "display" not in rec and "profile" not in rec and "time" not in rec,
          "one failure stops none of the others (%r)" % (rec,))
    check(sh.logged.has("system: preferences reset: Profile, Display, Date & time, Boot apps; failed: Power "
                        "(storage error 5)"),
          "the log names pages only")
    check(not fw.shared(), "and the profile is revoked")
    h.down()

    sh = boot(rec=FULL, selection=("wear", "wearwk"))
    fw = wearer(FG)
    ask(sh, 4)
    rec0 = raw(FILE)
    rp2.refuse["after"], rp2.refuse["count"] = 0, 10 ** 6
    press(sh, A)
    rp2.refuse["count"] = 0
    msg = band(DANGER)
    check(msg == "Nothing reset: storage error 16.", "a volume that refuses every write: nothing reset (%r)" % (msg,))
    check(not fw.shared() and raw(FILE) == rec0, "the file is whole and sharing is off anyway")
    check(gens()[0] and gens()[1], "the apps still run")
    h.down()

    h.case("system: Reset preferences checks again on A")
    sh = boot(rec=FULL)
    ask(sh, 4)
    sys.modules["zeniba_profile"].stop_sharing(sh)
    press(sh, A)
    check(sh.mode == "sysask" and "Changed since you looked" in text() and "Apps lose" not in text(),
          "sharing turned off meanwhile: asks again with the new list (%r)" % (texts(),))
    press(sh, A)
    check(sh.mode == "system" and stored() == {"v": 1, "future": {"x": 1}}, "the next A resets")
    h.down()


def case_forget():
    h.case("system: Forget all networks asks with what ends, keeps on B, forgets on A")
    sh = boot(ms=1500)
    zw = sys.modules["zeniba_wifi"]
    sh.svc.live_transfers = lambda: 2
    before = raw("/system/wifi.json")
    ask(sh, 5)
    t = text()
    check(sh.mode == "sysask" and texts()[1:4] == ["Forgets 2 saved networks", "and passwords. 2 transfers",
                                                    "will end. Leaves lab-net."],
          "the question: how many, what ends, which link (%r)" % (texts(),))
    check(texts()[-6:] == ["A", "FORGET", "B", "KEEP", "C", "KEEP"] and "Kept: apps, files and" in t,
          "A forgets, B and C keep (%r)" % (texts(),))
    shot("system-forget")
    press(sh, C)
    check(raw("/system/wifi.json") == before and zw.status()["link"] == "up", "C keeps the networks and the link")
    ask(sh, 5)
    sh.svc.live_transfers = lambda: 3
    press(sh, A)
    check(sh.mode == "sysask" and "Changed since you looked" in text() and "3 transfers will end." in text(),
          "a new transfer since the question: asks again (%r)" % (texts(),))
    press(sh, A)
    del sh.svc.live_transfers
    check(sh.mode == "system" and band(PANEL).startswith("All networks forgotten. Wi-Fi is off."),
          "the next A forgets (%r)" % (texts(),))
    check(json.loads(raw("/system/wifi.json")) == {"v": 1, "selected": None, "networks": []}
          and zw.status()["link"] == "off", "the file holds no network and the link is off")
    check(sh.logged.has("system: forgot all networks (2 saved"), "the log counts")
    log_clean(sh, "forget")
    run(sh, 5000)
    check(zw.status()["link"] == "off", "nothing joins again")
    ask(sh, 5)
    check(sh.mode == "system" and "No saved networks. Nothing changed." in band(PANEL), "then nothing to forget")
    h.down()

    h.case("system: Forget all refuses during a join, an unreadable file and a missing volume")
    sh = boot(ms=1500)
    zw = sys.modules["zeniba_wifi"]
    before = raw("/system/wifi.json")
    dev.RADIO["up_after"] = None
    zw.join_network("cafe-open")
    run(sh, 50)
    ask(sh, 5)
    check(sh.mode == "system" and "A join is running. Cancel it on the Wi-Fi page first." in band(DANGER),
          "a running trial join is refused before asking (%r)" % (texts(),))
    zw.cancel_join()
    dev.RADIO["up_after"] = 0
    ask(sh, 5)
    zw.join_network("cafe-open")
    dev.RADIO["up_after"] = None
    press(sh, A)
    check(sh.mode == "system" and "A join is running" in band(DANGER) and raw("/system/wifi.json") == before,
          "and when it starts after the question (%r)" % (texts(),))
    dev.RADIO["up_after"] = 0
    zw.cancel_join()
    h.flaky_public(10 ** 6)
    ask(sh, 5)
    h.flaky_public(0)
    check(sh.mode == "system" and "Wi-Fi file unreadable. Not changed." in band(DANGER),
          "an unreadable file is refused (%r)" % (texts(),))
    import zeniba_volumes as zv

    zv.release_public()
    ask(sh, 5)
    check("Wi-Fi file unavailable. Not changed." in band(DANGER), "so is a missing volume (%r)" % (texts(),))
    h.down()

    h.case("system: Forget all replaces a malformed file; a failed write or leave is reported")
    sh = boot(wifi=b'{"v": 1, "networks": 7}')
    ask(sh, 5)
    check(texts()[1:4] == ["The Wi-Fi file is", "malformed. It becomes an", "empty list."],
          "a malformed file: the question says it (%r)" % (texts(),))
    press(sh, A)
    check(json.loads(raw("/system/wifi.json")) == {"v": 1, "selected": None, "networks": []},
          "the file is replaced")
    h.down()

    sh = boot(ms=1500)
    zw = sys.modules["zeniba_wifi"]
    before = raw("/system/wifi.json")
    real = zw._write
    zw._write = lambda rec, promote: (_ for _ in ()).throw(OSError(28))
    try:
        ask(sh, 5)
        press(sh, A)
    finally:
        zw._write = real
    check(band(DANGER) == "Not forgotten: storage error 28. Nothing changed." and raw("/system/wifi.json") == before
          and zw.status()["link"] == "up", "a failed write changes nothing (%r)" % (texts(),))
    real = zw._go_offline
    zw._go_offline = lambda svc: (_ for _ in ()).throw(OSError(5))
    try:
        ask(sh, 5)
        press(sh, A)
    finally:
        zw._go_offline = real
    check(band(DANGER) == "Forgotten, but leaving the network failed: storage error 5.",
          "a leave that fails after the write: partial, said precisely (%r)" % (texts(),))
    shot("system-forget-partial")
    h.down()

    h.case("system: no network module: no question")
    sh = boot()
    sh.wifi = None
    ask(sh, 5)
    check(sh.mode == "system" and "No Wi-Fi settings in this image." in band(DANGER), "refused (%r)" % (texts(),))
    info(sh, 2)
    check(lines(sh)[0] == "Wi-Fi: unavailable", "the facts say so")
    h.down()


case_menu()
case_device()
case_storage()
case_network()
case_reset_display()
case_reset_all()
case_forget()
h.finish("system")

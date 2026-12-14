# SPDX-License-Identifier: Apache-2.0
#
# U05 fixture: the V1 candidate on the host (docs/v1-qualification.md).
# All five shell extensions attached together, the reference apps from
# apps/, and the wearer workflow on one public volume across reboots:
# install over USB, eject, choose and boot the defaults, Home, inspect and
# stop the worker, delete its package, then break and repair the clock.
#
#   micropython -X heapsize=96M candidate.py <src> <fakes> <volumes test dir>
#
# Prints "candidate: ok".
import json
import sys

import shellkit
from shellkit import (A, B, BASE, C, DOWN, FG, HELD, HOME, RUNNING, UP, WIFI, WK, board, check,  # noqa: F401
                      clock_seconds, dev, disk_boot, h, last_shell_text, press, rp2, run, select, shell, volume,
                      z, zdc)

# The boot unmounts the host root, so the shell cannot import a module from
# <src> later: shellkit.boot() imports the names in EXTRA fresh, before that.
TASK_MODULES = ("zeniba_procman", "zeniba_prefs", "zeniba_files", "zeniba_netapi", "zeniba_power")
# What zeniba_prefs brings in: SET06's Wi-Fi page and the keyboard it
# imports, SET01's Display page and device file, SET07's Power page,
# SET09B's Date & time page, SET08's Profile page and SET10's System page.
LIBS = ("zeniba_wifi_page", "zeniba_keyboard", "zeniba_display", "zeniba_device", "zeniba_power_page",
        "zeniba_time_page", "zeniba_profile", "zeniba_system")
# The pages, which attach as extensions, in zeniba_prefs.PAGES order.
PAGES = ("zeniba_display", "zeniba_wifi_page", "zeniba_power_page", "zeniba_time_page", "zeniba_profile",
         "zeniba_system")
# rows of the Settings menu
SETTINGS = ("Wi-Fi", "Display", "Power", "Date & time", "Profile", "Boot apps", "System")
shellkit.EXTRA = shellkit.EXTRA + ("zeniba_wifiscan",) + TASK_MODULES + LIBS

SRC = sys.argv[1]
STOPPED, REQUESTED = 2, 1


def _read(rel):
    with open(SRC + "/" + rel, "rb") as f:
        return f.read()


# Read now, while the host root is still mounted.
REF = {
    "apps/clock/main.py": _read("apps/clock/main.py"),
    "apps/minutely/app.json": _read("apps/minutely/app.json"),
    "apps/minutely/worker.py": _read("apps/minutely/worker.py"),
}
SOURCES = dict((m, _read(m + ".py").decode()) for m in TASK_MODULES + LIBS)
ROWS = ["Processes", "Settings", "Files", "Screen off", "Sleep", "USB disk mode",
        "Storage and recovery"]
# docs/launcher.md, "Reserved rows and owned workers".
RANGES = {"zeniba_procman": (100, 199), "zeniba_prefs": (200, 299), "zeniba_files": (200, 299),
          "zeniba_netapi": (300, 399), "zeniba_power": (300, 399), None: (900, 910)}


# ---- SET06: the radio a Wi-Fi scan and a join meet ----
# The scan stand-in: a scan runs SCAN["ms"] on the virtual clock and hears
# AIR_ROWS. WLAN reports the current port's link, the way CYW43 does.
AIR_ROWS = [(b"lab-net", -48, True, 6), (b"cafe-open", -61, False, 1), (b"home-net", -70, True, 11)]
SCAN = {"token": 0, "active": False, "at": 0, "ms": 1500, "starts": 0, "cancels": 0}
PORT = [None]
_BasePort = dev.Port


class _Port(_BasePort):
    def __init__(self):
        _BasePort.__init__(self)
        PORT[0] = self

    def rssi(self):
        return -50 if self.joined is not None else None

    def ip(self):
        return "192.168.4.20"


class _WLAN:
    def __init__(self, iface):
        pass

    def active(self, on=None):
        port = PORT[0]
        return None if on is not None else port is not None and port.joined is not None

    def status(self, what=None):
        port = PORT[0]
        if port is None or port.joined is None:
            return 0
        return 3 if port.link_up() else 1


class _Network:
    STA_IF = 0
    WLAN = _WLAN


def _scan_start(timeout_ms):
    if SCAN["active"]:
        raise OSError(16)
    SCAN["token"] += 1
    SCAN.update(active=True, at=z._ticks_ms())
    SCAN["starts"] += 1
    return SCAN["token"]


def _scan_poll(token):
    if token != SCAN["token"]:
        raise ValueError("token")
    if not SCAN["active"]:
        return _zeniba_net.SCAN_ECANCELLED
    if z._ticks_ms() - SCAN["at"] < SCAN["ms"]:
        return None
    return len(AIR_ROWS)


def _scan_results(token):
    if token != SCAN["token"] or not SCAN["active"]:
        raise ValueError("token")
    SCAN["active"] = False
    return list(AIR_ROWS), 0


def _scan_cancel(token):
    if token == SCAN["token"] and SCAN["active"]:
        SCAN["active"] = False
        SCAN["cancels"] += 1


import _zeniba_net  # noqa: E402

sys.modules["network"] = _Network()
dev.Port = _Port
_zeniba_net.scan_active = lambda: SCAN["active"]
_zeniba_net.scan_start = _scan_start
_zeniba_net.scan_poll = _scan_poll
_zeniba_net.scan_results = _scan_results
_zeniba_net.scan_cancel = _scan_cancel


def stage(name):
    """A step of the workflow. Unlike h.case() it keeps the flash, so the
    next step starts from what this one left."""
    print("-- " + name)


def case_attach():
    h.case("attach: all five extensions attach in EXTENSIONS order; rows in order")
    volume(BASE, selection=("clock", None))
    sh = shell()
    check([e for e in sh.extensions if e not in PAGES] == list(TASK_MODULES)
          and [e for e in sh.extensions if e in PAGES] == list(PAGES),
          "all five extensions attached, and the three pages (%r)" % (sh.extensions,))
    labels = [r[2] for r in sh.rows]
    check(labels == ROWS, "rows in order (%r)" % (labels,))
    check(sh.mode == "app" and z.phase(FG) == RUNNING, "the saved clock runs with every extension attached")
    check(board._state["backlight"] == 128, "the candidate shell runs at backlight 128 (%r)" % (board._state["backlight"],))
    check(sh.level == 128, "128 is the wearer's level until one is saved (%r)" % (sh.level,))


def case_recovery_backlight():
    h.case("backlight: recovery and USB disk mode at 230, the launcher back at 128 (SET00)")
    volume(BASE, selection=("clock", None))
    sh = shell()
    press(sh, HOME)
    check(select(sh, "Storage and recovery"), "recovery listed")
    press(sh, A)
    check(sh.mode == "recovery" and board._state["backlight"] == 230,
          "recovery from the launcher runs at 230 (%r)" % (board._state["backlight"],))
    labels = [i[0] for i in sh.recovery_items]
    for _ in range(labels.index("Format the app volume")):
        press(sh, DOWN)
    press(sh, A)
    check(sh.mode == "confirm" and board._state["backlight"] == 230, "the erase confirmation runs at 230")
    press(sh, A)
    labels = [i[0] for i in sh.recovery_items]
    for _ in range((labels.index("Open the launcher") - sh.sel) % len(labels)):
        press(sh, DOWN)
    press(sh, A)
    check(sh.mode == "launcher" and board._state["backlight"] == 128,
          "returning from recovery restores 128 (%r)" % (board._state["backlight"],))
    check(select(sh, "Screen off"), "Screen off listed")
    press(sh, A)
    check(sh.mode == "blank" and board._state["backlight"] == 0, "Screen off still darkens the panel")
    press(sh, A)
    check(board._state["backlight"] == 128, "and its wake still restores 128 (%r)" % (board._state["backlight"],))
    real = sh.stop_all

    def refuse():
        raise OSError(16, "an app did not stop")

    sh.stop_all = refuse
    seen = []
    light = board.backlight

    def spy(level):
        seen.append(level)
        light(level)

    board.backlight = spy
    try:
        if sh.mode == "app":
            press(sh, HOME)
        check(select(sh, "USB disk mode"), "USB disk mode listed")
        press(sh, A)
    finally:
        sh.stop_all = real
        board.backlight = light
    check(230 in seen and sh.mode == "launcher" and board._state["backlight"] == 128,
          "a refused USB disk mode runs at 230, then the launcher is back at 128 (%r)" % (seen,))
    h.down()


def case_wearer_level():
    h.case("backlight: every way back lights the saved level; idle over the running apps (SET01)")
    volume(BASE, selection=("clock", "ticker"))
    sh = shell()
    open_row(sh, "Display")
    check(sh.mode == "display", "Display opens its page (%r)" % sh.mode)
    import zeniba_display as zd

    zd.PREFS.save(level=176, dim=15, off=30)
    sh = shell()
    lit = board._state
    check(lit["backlight"] == 176 and sh.level == 176, "the saved level is in use after a boot (%r)" % (sh.level,))
    press(sh, HOME)
    check(select(sh, "Screen off"), "Screen off listed")
    press(sh, A)
    check(sh.mode == "blank" and lit["backlight"] == 0, "Screen off darkens the panel")
    run(sh, 40000)
    check(sh.mode == "blank" and lit["backlight"] == 0 and not sh.blanked, "and the idle times leave it alone")
    press(sh, A)
    check(lit["backlight"] == 176, "the wake from Screen off lights the saved level (%r)" % (lit["backlight"],))
    check(sh.mode == "app", "and resumes the clock")
    press(sh, HOME)
    check(select(sh, "Screen off"), "Screen off listed")
    press(sh, A)
    run(sh, 40000)
    sh.open_launcher("the app ended")
    run(sh, 20)
    check(lit["backlight"] == 176, "a dark screen left without a key lights the saved level (%r)"
          % (lit["backlight"],))
    import zeniba_power

    zeniba_power._sleep = lambda ms: None
    check(select(sh, "Sleep"), "Sleep listed")
    press(sh, A)
    check(sh.mode == "sleep" and lit["backlight"] == 0, "Sleep darkens the panel")
    press(sh, A)
    check(lit["backlight"] == 176, "the wake from Sleep lights the saved level (%r)" % (lit["backlight"],))
    run(sh, 1000)
    check(sh.mode == "app" and z.phase(FG) == RUNNING and z.occupant(WK), "the saved apps run again")
    fg, wk = z.occupant(FG), z.occupant(WK)
    run(sh, 15100)
    check(lit["backlight"] == 48 and not sh.blanked, "dim over the running clock (%r)" % (lit["backlight"],))
    run(sh, 15100)
    check(lit["backlight"] == 0 and sh.blanked, "then off")
    press(sh, HOME)
    check(lit["backlight"] == 176 and sh.mode == "app" and z.phase(FG) == RUNNING,
          "the wake press lights the saved level and does not hold the clock (%r)" % (sh.mode,))
    check((z.occupant(FG), z.occupant(WK)) == (fg, wk), "the same clock and worker run")
    # A dimmed launcher, then Screen off: the press undims and darkens.
    press(sh, HOME)
    check(select(sh, "Screen off"), "Screen off listed")
    run(sh, 15100)
    check(lit["backlight"] == 48, "the launcher dims")
    press(sh, A)
    run(sh, 100)
    check(sh.mode == "blank" and lit["backlight"] == 0, "Screen off from a dimmed launcher stays dark (%r)"
          % (lit["backlight"],))
    press(sh, A)
    press(sh, HOME)
    check(select(sh, "Storage and recovery"), "recovery listed")
    run(sh, 15100)
    press(sh, A)
    run(sh, 60000)
    check(sh.mode == "recovery" and lit["backlight"] == 230, "recovery from a dimmed launcher stays at 230 (%r)"
          % (lit["backlight"],))
    sh = shell(held=C)
    run(sh, 60000)
    check(sh.mode == "recovery" and lit["backlight"] == 230, "a gesture boot ignores the saved level and times")
    h.down()


def case_coexist():
    h.case("coexist: reserved row ranges, one home claimant, distinct screens")
    volume(BASE, selection=("clock", None))
    sh = shell()
    bad = [(r[2], r[0], r[5]) for r in sh.rows
           if r[5] not in RANGES or not RANGES[r[5]][0] <= r[0] <= RANGES[r[5]][1]]
    check(not bad, "each extension's rows lie in its reserved range (%r)" % (bad,))
    homes = [owner for fn, owner in sh.hooks["home"]]
    check(homes == ["zeniba_procman"], "exactly one home hook, U02's (%r)" % (homes,))
    try:
        sh.on("home", lambda gen: True)
        refused = False
    except ValueError:
        refused = True
    check(refused and len(sh.hooks["home"]) == 1, "a second home claimant is refused")
    owners = sorted((mode, v[1]) for mode, v in sh.screens.items())
    check(owners == [("autolight", "zeniba_power_page"), ("blank", "zeniba_power"), ("bootapps", "zeniba_prefs"), ("datetime", "zeniba_time_page"),
                     ("display", "zeniba_display"), ("displevel", "zeniba_display"),
                     ("disppick", "zeniba_display"), ("dispreset", "zeniba_display"), ("files", "zeniba_files"),
                     ("filesdel", "zeniba_files"), ("power", "zeniba_power_page"), ("procs", "zeniba_procman"),
                     ("profile", "zeniba_profile"), ("profilekb", "zeniba_profile"),
                     ("profileshare", "zeniba_profile"),
                     ("setclock", "zeniba_prefs"),
                     ("settings", "zeniba_prefs"),
                     ("sleep", "zeniba_power"), ("sysask", "zeniba_system"), ("sysinfo", "zeniba_system"),
                     ("system", "zeniba_system"), ("timesync", "zeniba_time_page"), ("wifi", "zeniba_wifi_page"),
                     ("wifiask", "zeniba_wifi_page"), ("wifijoin", "zeniba_wifi_page"), ("wifikb", "zeniba_wifi_page"),
                     ("wifinet", "zeniba_wifi_page"), ("wifipick", "zeniba_wifi_page"),
                     ("wifiprof", "zeniba_wifi_page"), ("wifiscan", "zeniba_wifi_page")],
          "each screen has one owner (%r)" % (owners,))
    steps = sorted(owner for fn, owner in sh.hooks["step"])
    check(steps == ["zeniba_display", "zeniba_netapi", "zeniba_power", "zeniba_power_page", "zeniba_profile",
                    "zeniba_system", "zeniba_time_page", "zeniba_wifi_page"],
          "step hooks: display, netapi, power, the power, profile, system, time and Wi-Fi pages (%r)" % (steps,))


# Every call of the supervisor's stop: (slot, gen, expected), expected
# meaning the running shell had marked it with expect() first, as
# stop_slot(), stop_package() and quiesce() do. CUR[0] is that shell.
ROUTE = []
CUR = [None]
SPY = [False]


def route_spy():
    """Wraps _zeniba.stop once; the wrapper stays for the whole run."""
    if SPY[0]:
        return
    real = z.stop

    def stop(slot, gen):
        sh = CUR[0]
        ROUTE.append((slot, gen, sh is not None and (slot, gen) in sh.expected))
        return real(slot, gen)

    z.stop = stop
    SPY[0] = True


def boot_once(held=0, **board_state):
    """A reset of the badge that keeps the flash, with the stop spy on.

    Keyword arguments go to board._reset() through shell()."""
    route_spy()
    sh = shell(held=held, **board_state)
    CUR[0] = sh
    return sh


def case_routing():
    h.case("coexist: every stop an extension makes goes through the shell")
    for m in TASK_MODULES + LIBS:
        src = SOURCES[m]
        check("z.stop(" not in src and "_zeniba.stop" not in src,
              "%s does not call the supervisor's stop directly" % m)
    files = dict(BASE)
    files.update(REF)
    volume(files, selection=("clock", "minutely"), wifi=WIFI)
    del ROUTE[:]
    sh = boot_once()
    run(sh, 1000)
    wk = z.occupant(WK)
    open_row(sh, "Processes")
    press(sh, DOWN)
    press(sh, B)
    run(sh, 100)
    check(z.occupant(WK) == 0 and sh.mode == "procs", "Processes stopped the worker")
    check([(s, g) for s, g, e in ROUTE] == [(WK, wk)], "one supervisor stop, for the worker (%r)" % (ROUTE,))
    check(ROUTE and all(e for s, g, e in ROUTE), "every stop routed through the shell's expect() (%r)" % (ROUTE,))


def open_row(sh, label):
    """From anywhere: the launcher, then A on the row called label."""
    if sh.mode == "app":
        press(sh, HOME)
    elif sh.mode != "launcher":
        sh.open_launcher("")
    if label in SETTINGS:
        return check(shellkit.open_setting(sh, label), "Settings lists %r" % label)
    check(select(sh, label), "launcher lists %r" % label)
    press(sh, A)


def wifi_row(sh, label):
    """Selects the row of the Wi-Fi screen in front whose label starts with
    label."""
    scr = sh.screens[sh.mode][0] if sh.mode in sh.screens else None
    labels = [r[1] for r in scr.rows(sh)] if hasattr(scr, "rows") else []
    hit = [i for i, l in enumerate(labels) if l.startswith(label)]
    check(hit, "%s lists %r (%r)" % (sh.mode, label, labels))
    if not hit:
        return
    for _ in range((hit[0] - scr.sel) % len(labels)):
        press(sh, DOWN)


def sleep_and_wake(sh):
    import zeniba_power

    zeniba_power._sleep = lambda ms: None
    press(sh, HOME) if sh.mode == "app" else sh.open_launcher("")
    check(select(sh, "Sleep"), "Sleep listed")
    press(sh, A)
    check(sh.mode == "sleep" and sh.svc is None, "asleep, the network off")
    press(sh, A)
    run(sh, 1000)


def case_wifi():
    h.case("wifi: the page beside every extension; Sleep ends a join-once and wipes a typed password (SET06)")
    volume(BASE, selection=("clock", None), wifi=shellkit.WIFI)
    SCAN.update(token=0, active=False, ms=1500, starts=0, cancels=0)
    sh = shell()
    # Dim after 15 s and off after 30 s, so the idle times can act.
    sys.modules["zeniba_display"].PREFS.save(level=128, dim=15, off=30)
    sh = shell()
    run(sh, 1000)
    # The boot imports the modules fresh: these are the shell's.
    W, P = sys.modules["zeniba_wifi"], sys.modules["zeniba_wifi_page"]
    open_row(sh, "Wi-Fi")
    check(sh.mode == "wifi" and W.status()["link"] == "up", "Settings opens Wi-Fi, on lab-net (%r)" % (sh.mode,))
    if sh.mode != "wifi":
        # A mutant broke the way there; the cases after this one name it.
        h.down()
        return
    # A slow scan keeps the panel lit through the Display page's idle times.
    SCAN["ms"] = 20000
    wifi_row(sh, "Join a network")
    press(sh, A)
    check(sh.mode == "wifiscan" and SCAN["active"], "a scan runs")
    run(sh, 16000)
    check(board._state["backlight"] == 128 and not sh.blanked, "no dim while scanning (%r)"
          % (board._state["backlight"],))
    run(sh, 4500)
    check(P.SCAN.phase == "done", "the scan finishes (%r)" % (P.SCAN.phase,))
    # Join once cafe-open, then Sleep: the wake rejoins the saved lab-net.
    wifi_row(sh, "cafe-open")
    press(sh, A)
    check(sh.mode == "wifinet", "cafe-open: join choices")
    press(sh, A)
    check(sh.mode == "wifiask", "Join once: asks before leaving lab-net")
    press(sh, A)
    run(sh, 600)
    st = W.status()
    check(st["ssid"] == "cafe-open" and st["source"] == "once" and st["selected"] == "lab-net",
          "on cafe-open once, lab-net still the choice (%r)" % (st,))
    sleep_and_wake(sh)
    run(sh, 600)
    st = W.status()
    check(st["ssid"] == "lab-net" and st["link"] == "up" and PORT[0].ssid == "lab-net",
          "after Sleep the badge is back on lab-net (%r)" % (st,))
    check(SCAN["cancels"] == 0 and not SCAN["active"], "no scan left behind (%r)" % (SCAN,))
    # A password half typed on the hidden keyboard, then Sleep: the
    # keyboard and the flow are gone.
    SCAN["ms"] = 1500
    open_row(sh, "Wi-Fi")
    wifi_row(sh, "Join a network")
    press(sh, A)
    run(sh, 1600)
    wifi_row(sh, "home-net")
    press(sh, A)
    press(sh, A)  # Join once
    k = P.KB.kb
    check(sh.mode == "wifikb" and k is not None and k.hidden and P.FLOW[0] is not None,
          "home-net: the password keyboard, hidden, for a join in progress (%r)" % (k,))
    press(sh, B)
    press(sh, B)
    drawn = [o[3] for o in board._state["shown"] if o[0] == "text"]
    check(k._n == 2 and "**" in drawn and not [t for t in drawn if "aa" in t],
          "a password half typed, drawn masked (%r)" % (drawn[:4],))
    sleep_and_wake(sh)
    check(k._n == 0 and bytes(k._buf) == bytes(len(k._buf)) and P.KB.kb is None and P.FLOW[0] is None,
          "Sleep wiped the password keyboard and dropped the flow")
    open_row(sh, "Wi-Fi")
    check(sh.mode == "wifi" and P.KB.kb is None, "Wi-Fi opens fresh on its page (%r)" % (sh.mode,))
    secret = [l for l in sh.logged.lines if "synthetic-key-1" in l or "cafe-open" in l or "lab-net" in l]
    check(not secret, "no SSID or key in the log (%r)" % (secret,))
    h.down()


def host_write(files):
    """The USB host writes files to the exported public volume: a FAT
    mount of the raw partition bytes, outside the firmware's gate."""
    import os
    import vfs

    bdev = rp2.Raw(h.PUBLIC[0], h.PUBLIC[1])
    vfs.mount(vfs.VfsFat(bdev), "/host")
    try:
        for name, data in files.items():
            parts = name.split("/")
            for i in range(1, len(parts)):
                try:
                    os.mkdir("/host/" + "/".join(parts[:i]))
                except OSError:
                    pass
            with open("/host/" + name, "wb") as f:
                f.write(data)
    finally:
        vfs.umount("/host")


def usb_copy(sh, files):
    """USB disk mode from the launcher row, the host copies files, eject.
    Returns whether every step happened; the flash keeps the result."""
    if sh.mode == "app":
        press(sh, HOME)
    elif sh.mode != "launcher":
        sh.open_launcher("")
    check(select(sh, "USB disk mode"), "USB disk mode listed")
    r0 = zdc._sim_log()[3]
    try:
        press(sh, A)
        check(False, "disk mode did not reset")
    except SystemExit:
        pass
    h.down()
    check(zdc._sim_log()[3] == r0 + 1, "one disk-mode reset requested")
    d = disk_boot()
    exported = d is not None and zdc.state() == zdc.EXPORTED
    check(exported, "the disk-mode boot exports the public volume")
    if exported:
        host_write(files)
    zdc._sim_eject()
    check(zdc.state() == zdc.EJECTED, "the host ejected the drive")
    h.down()
    return exported


def choose(sh, field, value):
    """Steps the Boot apps selector field (0 FG, 1 WK) with A until it shows value."""
    scr = sh.screens["bootapps"][0]
    while scr.row != field:
        press(sh, DOWN)
    for _ in range(len(scr.opts[field])):
        if scr.values()[field] == value:
            return True
        press(sh, A)
    return scr.values()[field] == value


def save_boot(sh):
    scr = sh.screens["bootapps"][0]
    while scr.row != 2:
        press(sh, DOWN)
    press(sh, A)


def stopped(sh, slot, gen):
    return [n for n in sh.notices if n[0] == STOPPED and n[1] == slot and n[2] == gen]


def case_clock_after_hard_reset():
    h.case("clock: after a hard reset with the timer at 2021, the first worker fetch is not ERR_CLOCK")
    files = dict(BASE)
    files.update(REF)
    volume(files, selection=("clock", "minutely"), wifi=WIFI)
    dev.requests[:] = []
    dev.HTTP.update(delay_ms=200, status=200, body=b"minutely ok")
    sh = boot_once(aon=(2021, 1, 1, 0, 0, 0))
    check(sh.logged.has("clock copied-from-pcf85063a"), "the boot log shows the copy (%r)" % (sh.logged.lines,))
    run(sh, 3000)
    w = worker_mod()
    check(w is not None and w.LATEST["seq"] >= 1 and w.LATEST["status"] == 0,
          "the first fetch ended OK, not ERR_CLOCK (%r)" % (w.LATEST if w else None,))
    check(len(dev.requests) == 1, "one request reached the scripted server (%r)" % (dev.requests,))
    dev.requests[:] = []
    dev.HTTP.update(delay_ms=200, status=200, body=b"minutely ok")
    sh = boot_once(aon=(2021, 1, 1, 0, 0, 0), rtc_status=1)
    check(sh.logged.has("clock unset"), "the control boot logs the refusal (%r)" % (sh.logged.lines,))
    run(sh, 3000)
    w = worker_mod()
    check(w is not None and w.LATEST["seq"] >= 1 and w.LATEST["status"] == 1,
          "the control: the timer at 2021 ends the fetch ERR_CLOCK (%r)" % (w.LATEST if w else None,))
    check(dev.requests == [], "the control opened no socket (%r)" % (dev.requests,))


def worker_mod():
    m = z.modules(WK)
    return None if m is None or "worker" not in m else m["worker"]


def workflow_install():
    h.case("workflow: install over USB, eject, choose and boot the defaults")
    files = dict((k, v) for k, v in BASE.items() if not k.startswith("apps/clock/"))
    volume(files, wifi=WIFI)
    del ROUTE[:]
    sh = boot_once()
    check(sh.mode == "launcher" and sh.catalog.get("clock") is None and sh.catalog.get("minutely") is None,
          "a fresh volume: the launcher, no clock and no minutely")
    install = dict(REF)
    install["apps/minutely/url.txt"] = b"https://updates.example/clock\r\n"
    usb_copy(sh, install)
    sh = boot_once()
    clock, mn = sh.catalog.get("clock"), sh.catalog.get("minutely")
    check(clock is not None and clock.can_foreground(), "clock is installed as a foreground app")
    check(mn is not None and mn.can_worker() and mn.service == "minutely",
          "minutely is installed as a worker with service minutely")
    with open("/system/apps/clock/main.py", "rb") as f:
        check(f.read() == REF["apps/clock/main.py"], "the installed clock is byte-identical")
    stage("workflow: Boot apps saves clock and minutely")
    open_row(sh, "Boot apps")
    check(sh.mode == "bootapps", "Boot apps opens its screen (%r)" % sh.mode)
    check(choose(sh, 0, "clock") and choose(sh, 1, "minutely"), "FG clock and WK minutely chosen")
    save_boot(sh)
    import zeniba_settings

    s = zeniba_settings.load()
    check(s["foreground"] == "clock" and s["worker"] == "minutely", "the pair is saved (%r)" % (s,))
    stage("workflow: the reboot starts the defaults")
    dev.requests[:] = []
    dev.HTTP.update(delay_ms=200, status=200, body=b"minutely ok")
    sh = boot_once()
    check(sh.logged.has("boot selection foreground='clock' worker='minutely'"), "the boot log shows the saved pair")
    t0 = z._ticks_ms()
    run(sh, 3000)
    check(z.phase(FG) == RUNNING and z.phase(WK) == RUNNING, "both defaults run after the reboot")
    check(len(clock_seconds(since=t0)) >= 2, "the reference clock draws the time (%r)" % (clock_seconds(since=t0),))
    w = worker_mod()
    check(w is not None and w.LATEST["seq"] >= 1 and w.LATEST["status"] == 0 and len(dev.requests) == 1,
          "the worker got the network and its first fetch ended OK (%r)" % (w.LATEST if w else None,))
    check(("tls", "updates.example") in dev.log, "USB url.txt selects the TLS host after eject and reboot")
    return sh


def workflow_home_stop(sh):
    stage("workflow: Home holds the clock and opens the launcher")
    import zeniba_procman

    fg, wk = z.occupant(FG), z.occupant(WK)
    n0 = len(zeniba_procman.MEASURE)
    press(sh, HOME)
    check(sh.mode == "launcher" and z.phase(FG) == HELD, "Home opens the launcher with the clock held (%r)" % sh.mode)
    check(len(zeniba_procman.MEASURE) == n0 + 1 and zeniba_procman.MEASURE[-1]["gen"] == fg,
          "U02's Home hook recorded the held clock")
    open_row(sh, "clock")
    check(sh.mode == "app" and z.phase(FG) == RUNNING and z.occupant(FG) == fg,
          "opening the held clock resumes its original generation")
    check(z.occupant(WK) == wk and z.phase(WK) == RUNNING and len(dev.requests) == 1,
          "launcher resume preserves the independent worker and its request count")
    press(sh, HOME)
    stage("workflow: Processes shows both slots and stops the worker")
    open_row(sh, "Processes")
    text = last_shell_text()
    check("FG clock #%d" % fg in text and "held" in text, "Processes shows the held clock (%r)" % text)
    check("WK Minutely #%d" % wk in text and "running independent" in text,
          "Processes shows minutely running independent (%r)" % text)
    import zeniba_netapi

    given = list(zeniba_netapi.INJECTED)
    n_req = len(dev.requests)
    press(sh, DOWN)
    press(sh, B)
    run(sh, 100)
    n = stopped(sh, WK, wk)
    check(n and n[0][3] == REQUESTED, "the worker stopped by request (%r)" % (n,))
    check(z.occupant(WK) == 0 and sh.mode == "procs" and "stopped" not in sh.reason,
          "worker stop: slot free, no error screen (%r %r)" % (sh.mode, sh.reason))
    check(z.occupant(FG) == fg and z.phase(FG) == HELD, "the held clock is untouched")
    check([(s, g) for s, g, e in ROUTE] == [(WK, wk)] and ROUTE[0][2],
          "the one stop routed through the shell (%r)" % (ROUTE,))
    run(sh, 70000)
    check(len(dev.requests) == n_req and zeniba_netapi.INJECTED == given,
          "no request and no hand-over after the stop")
    return sh


def workflow_delete(sh):
    stage("workflow: Files deletes the minutely package")
    open_row(sh, "Files")
    scr = sh.screens["files"][0]
    check(goto(sh, scr, "apps"), "/system lists apps")
    press(sh, A)
    check(goto(sh, scr, "minutely"), "/system/apps lists minutely")
    press(sh, B)
    check(sh.mode == "filesdel", "B on minutely asks first (%r)" % sh.mode)
    press(sh, A)
    check(sh.mode == "launcher" and sh.reason == "Deleted minutely", "the launcher says Deleted minutely (%r)"
          % sh.reason)
    import os

    try:
        os.stat("/system/apps/minutely")
        gone = False
    except OSError:
        gone = True
    check(gone and sh.catalog.get("minutely") is None and sh.catalog.get("clock") is not None,
          "the folder is gone and the clock stays listed")
    import zeniba_settings

    s = zeniba_settings.load()
    check(s["foreground"] == "clock" and s["worker"] is None, "the saved worker is cleared, the clock kept (%r)" % (s,))
    stage("workflow: the next boot starts the clock alone")
    dev.requests[:] = []
    sh = boot_once()
    run(sh, 2000)
    check(sh.logged.has("boot selection foreground='clock' worker=None"), "the boot log shows worker None")
    check(z.phase(FG) == RUNNING and z.occupant(WK) == 0 and dev.requests == [],
          "the clock runs, the worker slot is free, no request")
    return sh


def goto(sh, scr, name):
    """DOWN until the entry called name is selected."""
    for _ in range(len(scr.entries)):
        e = scr.entries[scr.sel][0]
        if (e.decode() if isinstance(e, bytes) else e) == name:
            return True
        press(sh, DOWN)
    return False


# A copy that stopped halfway: the clock without its last lines, which
# leaves start() calling a name that is not defined yet.
def broken_clock():
    src = REF["apps/clock/main.py"]
    return src[:src.index(b"def tick(")] + b"\n\ndef start(ctx):\n    draw()\n    tick_later()\n"


def workflow_repair(sh):
    stage("workflow: an interrupted copy breaks the clock")
    usb_copy(sh, {"apps/clock/main.py": broken_clock()})
    sh = boot_once()
    text = last_shell_text()
    check(sh.mode == "launcher" and "clock failed to start" in text,
          "the broken clock returns to the launcher with the reason (%r)" % text)
    check(z.occupant(FG) == 0, "the foreground slot is free")
    labels = [i.label for i in sh.items]
    check("USB disk mode" in labels and "Storage and recovery" in labels, "disk mode and recovery stay listed")
    stage("workflow: the recovery gesture starts nothing")
    sh = boot_once(held=C)
    check(sh.mode == "recovery" and z._s["inits"] == 0 and not dev.log,
          "C held at start: recovery, nothing started, no radio")
    check(sh.extensions == [], "a recovery boot attaches no extension (%r)" % (sh.extensions,))
    stage("workflow: copying the clock again repairs it")
    sh = boot_once()
    usb_copy(sh, {"apps/clock/main.py": REF["apps/clock/main.py"]})
    sh = boot_once()
    t0 = z._ticks_ms()
    run(sh, 2100)
    check(sh.mode == "app" and z.phase(FG) == RUNNING, "the repaired clock boots as the default")
    check(len(clock_seconds(since=t0)) >= 2, "the repaired clock draws the time")
    with open("/system/apps/clock/main.py", "rb") as f:
        check(f.read() == REF["apps/clock/main.py"], "the repaired clock is byte-identical")


def case_delete_running():
    h.case("Files: deleting a package stops its running worker first")
    files = dict(BASE)
    files.update(REF)
    volume(files, selection=("clock", "minutely"), wifi=WIFI)
    sh = boot_once()
    run(sh, 3000)
    wk = z.occupant(WK)
    check(wk != 0, "minutely runs as the worker")
    del ROUTE[:]
    # Record who holds the worker slot when zeniba_files removes its first
    # file: the stop must have freed it already. The boot re-imported the
    # extension, so patch the module attribute only after boot_once().
    import zeniba_files

    SEEN = []
    real_remove_tree = zeniba_files.remove_tree

    def spy_remove_tree(path, depth=0):
        if not SEEN:
            SEEN.append(z.occupant(WK))
        return real_remove_tree(path, depth)

    zeniba_files.remove_tree = spy_remove_tree
    try:
        press(sh, HOME)
        open_row(sh, "Files")
        scr = sh.screens["files"][0]
        check(goto(sh, scr, "apps"), "/system lists apps")
        press(sh, A)
        check(goto(sh, scr, "minutely"), "/system/apps lists minutely")
        press(sh, B)
        press(sh, C)
        check(sh.mode == "files" and z.occupant(WK) == wk and not ROUTE,
              "cancelling deletion keeps the active worker")
        with open("/system/apps/minutely/worker.py", "rb") as f:
            check(f.read() == REF["apps/minutely/worker.py"], "cancel preserves the worker source")
        press(sh, B)
        press(sh, A)
        run(sh, 100)
        check(z.occupant(WK) == 0 and [(s, g, e) for s, g, e in ROUTE] == [(WK, wk, True)],
              "the running worker was stopped through the shell before the delete (%r)" % (ROUTE,))
        check(SEEN and SEEN[0] == 0,
              "the worker slot was already free when the first file was removed (%r)" % (SEEN,))
    finally:
        zeniba_files.remove_tree = real_remove_tree


def case_power_states():
    h.case("power: rear lights, auto brightness and Wi-Fi power saving over Screen off and Sleep (SET07)")
    volume(BASE, selection=("clock", "ticker"), wifi=WIFI)
    shell()
    import zeniba_display as zd
    import zeniba_power_page as pp

    pp.PREFS.save(rear=1, psave=True)
    zd.PREFS.save(auto=True, cal=[200, 3000])
    sh = shell()
    import zeniba_power

    zeniba_power._sleep = lambda ms: None
    lit = board._state
    lit["light"] = 3000
    run(sh, 100)
    check(lit["lights"] == [48] * 4 and lit["backlight"] == 230 and sh.svc.power_save is True,
          "a boot lights the rear, follows the light and saves radio power (%r %r)" % (lit["lights"], lit["backlight"]))
    press(sh, HOME)
    check(select(sh, "Screen off"), "Screen off listed")
    press(sh, A)
    check(sh.mode == "blank" and lit["backlight"] == 0 and lit["lights"] == [0] * 4,
          "Screen off turns the rear lights off (%r)" % (lit["lights"],))
    lit["light"] = 200
    run(sh, 20000)
    check(lit["backlight"] == 0 and lit["lights"] == [0] * 4,
          "Screen off stays dark while the light changes (%r)" % (lit["backlight"],))
    press(sh, A)
    run(sh, 100)
    check(sh.mode == "app" and lit["backlight"] == 48 and lit["lights"] == [48] * 4,
          "the wake lights both, at the level the light gives (%r %r)" % (lit["backlight"], lit["lights"]))
    press(sh, HOME)
    check(select(sh, "Screen off"), "Screen off listed")
    press(sh, A)
    sh.open_launcher("the app ended")
    run(sh, 20)
    check(lit["lights"] == [48] * 4 and lit["backlight"] == 48,
          "a dark screen left without a key lights both (%r)" % (lit["lights"],))
    check(select(sh, "Sleep"), "Sleep listed")
    press(sh, A)
    check(sh.mode == "sleep" and lit["backlight"] == 0 and lit["lights"] == [0] * 4 and sh.svc is None,
          "Sleep turns the rear lights off (%r)" % (lit["lights"],))
    lit["light"] = 3000
    run(sh, 20000)
    check(lit["backlight"] == 0, "Sleep stays dark while the light changes (%r)" % (lit["backlight"],))
    press(sh, A)
    run(sh, 1000)
    check(sh.mode == "app" and lit["lights"] == [48] * 4 and lit["backlight"] == 230,
          "the wake from Sleep lights both again (%r %r)" % (lit["lights"], lit["backlight"]))
    check(sh.svc is not None and sh.svc.power_save is True, "the new network service saves radio power too")
    h.down()


def case_local_time():
    h.case("time: the installed clock shows local time, and again after Sleep with a new generation (SET09B)")
    files = dict(BASE)
    files["apps/clock/main.py"] = REF["apps/clock/main.py"]
    volume(files, selection=("clock", "ticker"), wifi=WIFI)
    shell()
    import zeniba_time_page as tp

    tp.PREFS.save(off=120, h24=False)
    sh = shell(base=(2026, 12, 9, 22, 30, 0))
    import zeniba_power

    zeniba_power._sleep = lambda ms: None
    run(sh, 1500)
    gen = sh.procs[FG].gen
    frames = [f[2] for f in board._state["frames"] if isinstance(f[1], tuple) and f[1][0] == FG]
    text = " ".join(frames[-1]) if frames else ""
    check("12:30" in text and "AM" in text and "2026-12-10" in text and "UTC+02:00" in text,
          "the installed clock shows local time, 12:30 AM the next day (%r)" % (text,))
    press(sh, HOME)
    check(select(sh, "Sleep"), "Sleep listed")
    press(sh, A)
    check(sh.mode == "sleep" and sh.svc is None, "Sleep")
    press(sh, A)
    t0 = z._ticks_ms()
    run(sh, 1500)
    frames = [f[2] for f in board._state["frames"] if f[0] >= t0 and isinstance(f[1], tuple) and f[1][0] == FG]
    text = " ".join(frames[-1]) if frames else ""
    check(sh.procs[FG] is not None and sh.procs[FG].gen != gen and "UTC+02:00" in text and "AM" in text,
          "after the wake the new clock shows local time (%r)" % (text,))
    h.down()


def case_two_handovers():
    h.case("time and profile: both guest modules and both events reach the clock, and again after Sleep (SET08, SET09B)")
    files = dict(BASE)
    files["apps/clock/main.py"] = REF["apps/clock/main.py"]
    volume(files, selection=("clock", "ticker"), wifi=WIFI)
    shell()
    import zeniba_profile as zpr
    import zeniba_time_page as tp

    tp.PREFS.save(off=120, h24=False)
    zpr.PREFS.save(n="Ada Example", d="badge-7", s=True)
    sh = shell(base=(2026, 12, 9, 22, 30, 0))
    import zeniba_power

    zeniba_power._sleep = lambda ms: None
    posts = []
    real = z.post

    def spy(slot, gen, kind, arg):
        posts.append((slot, gen, kind))
        return real(slot, gen, kind, arg)

    z.post = spy
    try:
        for when in ("at boot", "after Sleep"):
            t0 = z._ticks_ms()
            if when != "at boot":
                press(sh, HOME)
                check(select(sh, "Sleep"), "Sleep listed")
                del posts[:]
                press(sh, A)
                press(sh, A)
            run(sh, 1500)
            gen = sh.procs[FG].gen
            mods = z.modules(FG)
            fg = sorted(k for s, g, k in posts if s == FG and g == gen and k in (0x4210, 0x4220))
            check(mods.get("zeniba_time") is not None and mods.get("zeniba_wearer") is not None
                  and mods["zeniba_time"].label() == "UTC+02:00" and mods["zeniba_wearer"].get("name") == "Ada Example",
                  "%s the clock holds zeniba_time and zeniba_wearer" % when)
            check(fg == [0x4210, 0x4220], "%s one EV_LOCALTIME and one EV_WEARER for this generation (%r)" % (when, posts))
            frames = [f[2] for f in board._state["frames"] if f[0] >= t0 and isinstance(f[1], tuple) and f[1][0] == FG]
            text = " ".join(frames[-1]) if frames else ""
            check("12:30" in text and "AM" in text and "UTC+02:00" in text,
                  "%s the clock draws local time beside the profile (%r)" % (when, text))
    finally:
        z.post = real
    h.down()


def case_profile():
    h.case("profile: the snapshot beside zeniba_net, new copies after Sleep, gone when sharing ends (SET08)")
    volume(BASE, selection=("clock", "ticker"), wifi=WIFI)
    shell()
    import zeniba_profile as zpr

    zpr.PREFS.save(n="Ada Example", d="badge-7", s=True)
    sh = shell()
    import zeniba_power

    zeniba_power._sleep = lambda ms: None
    zpr = sys.modules["zeniba_profile"]  # this boot's module
    run(sh, 300)
    fw, ww = z.modules(FG).get("zeniba_wearer"), z.modules(WK).get("zeniba_wearer")
    check(fw is not None and ww is not None and fw.get("name") == "Ada Example" and ww.get("device") == "badge-7",
          "both apps of a boot get zeniba_wearer")
    check("zeniba_net" in z.modules(WK) and z.modules(WK)["zeniba_net"] is not ww,
          "the worker keeps zeniba_net beside it")
    gens = sh.procs[FG].gen, sh.procs[WK].gen
    press(sh, HOME)
    check(select(sh, "Sleep"), "Sleep listed")
    press(sh, A)
    press(sh, A)
    run(sh, 1000)
    nf, nw = z.modules(FG).get("zeniba_wearer"), z.modules(WK).get("zeniba_wearer")
    check((sh.procs[FG].gen, sh.procs[WK].gen) != gens and nf is not None and nw is not None and nf is not fw
          and nw is not ww and nf.get("name") == "Ada Example",
          "after Sleep the new apps get zeniba_wearer (%r)" % ((nf, nw),))
    zpr.stop_sharing(sh)
    check(not nf.shared() and not nw.shared() and nw.get("name") == "", "Off empties both at once")
    check(zpr.PREFS.get("n") == "Ada Example" and sh.svc is not None, "the fields stay; the network is untouched")
    h.down()


def case_system():
    h.case("system: all seven Settings rows, both resets and Forget all with every extension; apps keep running (SET10)")
    files = dict(BASE)
    files.update(REF)
    files["assets/notes.txt"] = b"the wearer's own file"
    volume(files, selection=("clock", "minutely"), wifi=WIFI)
    sh = shell()
    run(sh, 1500)
    import zeniba_display as zd
    import zeniba_power_page as pw
    import zeniba_profile as zpr
    import zeniba_time_page as tp
    import zeniba_settings
    import zeniba_wifi

    zd.PREFS.save(level=176, dim=15)
    zd.apply(sh)
    pw.PREFS.save(rear=1, psave=True)
    pw.apply_psave(sh, True)
    tp.save(sh, off=120, h24=False)
    zpr.save(sh, n="Ada Example", s=True)
    run(sh, 300)
    fg, wk = sh.procs[FG].gen, sh.procs[WK].gen
    net = z.modules(WK).get("zeniba_net")
    fw = z.modules(FG).get("zeniba_wearer")
    check(net is not None and fw is not None and fw.shared() and zeniba_wifi.status()["link"] == "up"
          and zeniba_wifi.power_save() and board._state["lights"][0] > 0,
          "the worker holds zeniba_net, the clock the shared profile, the link is up, power saving and lights on")
    sh.open_launcher("")
    check(select(sh, "Settings"), "Settings listed")
    press(sh, A)
    rows = [s[1:] for s in board._frames("shell")[-1][2] if s[:1] in "> "]
    check(rows == list(SETTINGS), "all seven rows on the menu at once (%r)" % (rows,))
    for label in SETTINGS:
        open_row(sh, label)
        check(sh.mode not in ("launcher", "app"), "%s opens" % label)
        sh.open_launcher("")
    wifi0 = h.read("/system/wifi.json")
    pub0 = h.digest(h.PUBLIC)
    open_row(sh, "System")
    for _ in range(4):
        press(sh, DOWN)
    press(sh, A)
    check(sh.mode == "sysask", "Reset preferences asks")
    press(sh, A)
    check(sh.mode == "system" and not fw.shared(), "a fresh A resets; the clock loses the profile at once")
    check(json.loads(h.read("/zeniba/device.json")) == {"v": 1}, "every page's section is gone")
    sel = zeniba_settings.load()
    check((sel["foreground"], sel["worker"]) == (None, None), "no boot apps")
    procs = [getattr(sh.procs[s], "gen", None) for s in (FG, WK)]
    check(procs == [fg, wk] and z.modules(WK).get("zeniba_net") is net,
          "both apps keep running; the worker keeps zeniba_net")
    check(sh.level == 128 and not zeniba_wifi.power_save() and board._state["lights"][0] == 0,
          "the level, power saving and rear lights back at once")
    check(h.read("/system/wifi.json") == wifi0 and h.digest(h.PUBLIC) == pub0, "networks, apps and files kept")
    press(sh, DOWN)
    press(sh, A)
    check(sh.mode == "sysask", "Forget all networks asks")
    press(sh, A)
    run(sh, 300)
    check(json.loads(h.read("/system/wifi.json")) == {"v": 1, "selected": None, "networks": []}
          and zeniba_wifi.status()["link"] == "off", "every network forgotten; Wi-Fi off")
    check(sh.procs[WK] is not None and sh.procs[WK].gen == wk and z.phase(WK) in (RUNNING, HELD),
          "the worker keeps running without the link")
    open_row(sh, "Processes")
    check(sh.mode == "procs", "Processes still opens")
    sh = shell()
    run(sh, 1000)
    check(sh.procs[FG] is None and sh.procs[WK] is None and sys.modules["zeniba_wifi"].status()["link"] == "off",
          "the next boot starts no app and stays offline (%r)" % (sys.modules["zeniba_wifi"].status()["link"],))
    h.down()


case_attach()
case_local_time()
case_coexist()
case_wearer_level()
try:
    case_wifi()
except Exception as e:  # noqa: BLE001 - a mutant that breaks the way there must not hide the later cases
    check(False, "the Wi-Fi case ran to its end (%r)" % (e,))
    h.down()
case_routing()
case_delete_running()
case_clock_after_hard_reset()
case_power_states()
case_two_handovers()
case_profile()
case_system()
sh = workflow_install()
sh = workflow_home_stop(sh)
sh = workflow_delete(sh)
workflow_repair(sh)
# Last: it fails on purpose for mutants the workflow catches first.
case_recovery_backlight()
h.finish("candidate")

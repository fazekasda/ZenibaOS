# SPDX-License-Identifier: Apache-2.0
#
# SET09B fixture: the Date & time page, the local time apps see, Sync now
# and auto sync (docs/date-time.md), on the U03 image's modules with the
# reference clock from apps/clock.
#
#   micropython -X heapsize=96M timepage.py <src> <fakes> <volumes test dir>
#
# The network time is a scripted stand-in for SET09A's TimeQuery, put on the
# shell's real network service: no packet leaves the process. Prints
# "timepage: ok".
import json
import os
import sys

import shellkit
from shellkit import (A, B, BASE, C, DOWN, FG, HOME, UP, WIFI, board, check, h, last_shell_text, press,  # noqa: F401
                      run, shell, volume, z)

shellkit.EXTRA = shellkit.EXTRA + ("zeniba_prefs", "zeniba_files", "zeniba_display", "zeniba_device",
                                   "zeniba_power_page", "zeniba_time_page")
FILE = "/zeniba/device.json"
with open(sys.argv[1] + "/apps/clock/main.py", "rb") as _f:
    CLOCK_APP = _f.read()
FILES = dict(BASE)
FILES["apps/clock/main.py"] = CLOCK_APP
UNIX_2000 = 946684800
HOUR = 3600 * 1000
DAY = 24 * HOUR


def tp():
    return sys.modules["zeniba_time_page"]


def zp():
    return sys.modules["zeniba_prefs"]


def stored():
    try:
        return json.loads(h.read(FILE))
    except OSError:
        return None


def section():
    rec = stored()
    return None if rec is None else rec.get("time")


def boot(time=None, wifi=WIFI, selection=("clock", None), keep=False, **state):
    """A badge with the clock and the Wi-Fi file. The time section is time,
    or none at all; keep=True leaves the preference file as it is."""
    volume(FILES, selection, wifi=wifi)
    if not keep:
        shellkit.boot()
        try:
            os.mkdir("/zeniba")
        except OSError:
            pass
        with open(FILE, "wb") as f:
            f.write(json.dumps({"v": 1} if time is None else {"v": 1, "time": time}).encode())
        h.down()
    sh = shell(**state)
    run(sh, 100)
    return sh


def reboot(sh, net=None, **state):
    """A reset with the volumes as they are now, the RTC carried over. With
    net, the scripted time server (Net(sh, **net), in NET[0]) is in place
    before the first loop pass, so auto sync never reaches the real one."""
    now = rtc_s()
    shellkit.boot()
    h.down()
    t = zp().civil(now)[:6]
    sh = shell(base=t, **state)
    if net is not None:
        NET[0] = Net(sh, **net)
    run(sh, 100)
    return sh


NET = [None]


def without_page(**state):
    """A boot of an image without zeniba_time_page: the module is not
    imported before the host root goes, so the shell cannot find it."""
    extra = shellkit.EXTRA
    shellkit.EXTRA = tuple(m for m in extra if m != "zeniba_time_page")
    sys.modules.pop("zeniba_time_page", None)
    try:
        volume(FILES, ("clock", None), wifi=WIFI)
        sh = shell(**state)
        run(sh, 100)
    finally:
        shellkit.EXTRA = extra
    return sh


def rtc_s():
    st, t = board.rtc()
    return zp().seconds(t) if st == 0 else None


def to_launcher(sh):
    if sh.mode == "app":
        press(sh, HOME)
    elif sh.mode != "launcher":
        sh.open_launcher("")


def menu_labels(sh):
    return [i.label for i in sh.screens["settings"][0].items(sh)]


def page(sh, row=0):
    to_launcher(sh)
    check(shellkit.open_setting(sh, "Date & time") and sh.mode == "datetime",
          "Date & time opens from Settings (%r)" % sh.mode)
    for _ in range(row):
        press(sh, DOWN)
    return sh.screens["datetime"][0]


def clock_frames(since=0):
    return [f[2] for f in board._state["frames"] if f[0] >= since and isinstance(f[1], tuple) and f[1][0] == FG]


def clock_text(since=0):
    fs = clock_frames(since)
    return " ".join(fs[-1]) if fs else ""


class Net:
    """SET09A's query_time() and time_wait_ms() on the shell's service,
    scripted: each query answers after `after` ms with code and detail, the
    network's clock `skew` seconds ahead of the RTC at construction, and
    rtt_ms as given."""

    def __init__(self, sh, skew=0, code=0, detail=0, rtt=40, after=200):
        self.asked, self.cancelled = [], 0
        self.code, self.detail, self.rtt, self.after = code, detail, rtt, after
        self.base = (rtc_s() or 0) + skew
        self.base_at = z._ticks_ms()
        self.last = None
        self.attach(sh)

    def attach(self, sh):
        sh.svc.query_time = self.query
        sh.svc.time_wait_ms = self.wait

    def true_s(self):
        return self.base + (z._ticks_ms() - self.base_at) // 1000

    def wait(self):
        if self.last is None:
            return 0
        return max(0, 15000 - (z._ticks_ms() - self.last))

    def query(self, host, port=123):
        if self.wait():
            raise RuntimeError("within 15 s of the last lookup")
        self.last = z._ticks_ms()
        self.asked.append((self.last, host))
        return Query(self)


class Query:
    def __init__(self, net):
        self.net = net
        self.t0 = z._ticks_ms()
        self.code, self.detail = net.code, net.detail
        self.rtt_ms = net.rtt
        self.done = None

    def result(self):
        if self.done is None and z._ticks_ms() - self.t0 >= self.net.after:
            self.done = (self.code, self.detail)
        return self.done

    def utc(self):
        if self.done is None or self.done[0] != 0 or z._ticks_ms() - self.t0 - self.net.after > 60000:
            return None
        return self.net.true_s() + UNIX_2000

    def cancel(self):
        if self.done is None:
            self.done = (14, 0)
            self.net.cancelled += 1


class Sets:
    """Records rtc_set() calls; `keep=False` makes the RTC ignore them."""

    def __init__(self, keep=True):
        self.calls, self.keep = [], keep
        self.real = board.rtc_set
        board.rtc_set = self

    def __call__(self, text):
        self.calls.append(text)
        return self.real(text) if self.keep else 0

    def undo(self):
        board.rtc_set = self.real


def jump(sh, ms):
    """Virtual time passes at once, then the loop runs a little."""
    z._advance(ms)
    run(sh, 6000)


# ---- the page ----

def case_page():
    h.case("page: Date & time is page 40 in place of Set clock; nothing written on opening")
    sh = boot()
    labels = menu_labels(sh)
    check("zeniba_time_page" in sh.extensions, "the page attached (%r)" % (sh.extensions,))
    check(labels == ["Display", "Power", "Date & time", "Boot apps"], "Date & time is page 40 (%r)" % (labels,))
    check("Set clock" not in labels, "Set clock is gone (%r)" % (labels,))
    scr = page(sh)
    text = last_shell_text()
    check("DATE & TIME" in text and "UTC+00:00" in text and "12:00" in text and "24h" in text,
          "the page shows UTC+00:00, 12:00 and 24h by default (%r)" % (text,))
    check("Off" in text, "auto sync is shown off by default (%r)" % (text,))
    check(section() is None, "opening it writes nothing (%r)" % (stored(),))
    press(sh, C)
    check(sh.mode == "settings", "C goes back to Settings (%r)" % sh.mode)
    page(sh)
    press(sh, HOME)
    check(sh.mode == "launcher", "HOME leaves for the launcher (%r)" % sh.mode)
    del scr
    h.down()

    h.case("page: bad stored values read as the defaults")
    sh = boot(time={"off": 7, "h24": 1, "auto": "yes", "conf": -5})
    check(tp().PREFS.get("off") == 0 and tp().PREFS.get("h24") is True and tp().PREFS.get("auto") is False
          and tp().PREFS.get("conf") == 0, "offset 0, 24h, auto off (%r)" % (tp().PREFS.values,))
    h.down()
    for off in (-735, 855, "60", 60.0):
        sh = boot(time={"off": off})
        check(tp().PREFS.get("off") == 0, "offset %r reads as 0" % (off,))
        h.down()
    sh = boot(time={"off": -720})
    check(tp().PREFS.get("off") == -720, "-12:00 is kept")
    h.down()
    sh = boot(time={"off": 840})
    check(tp().PREFS.get("off") == 840, "+14:00 is kept")
    h.down()

    h.case("page: an image without the Date & time page keeps the Set clock row")
    sh = without_page()
    labels = menu_labels(sh)
    check("Set clock" in labels and "Date & time" not in labels,
          "without the page Set clock comes back (%r)" % (labels,))
    h.down()


def case_offset():
    h.case("offset: 15 min steps from -12:00 to +14:00, saved on A only")
    sh = boot()
    scr = page(sh, 1)
    press(sh, A)
    check(scr.edit == 0, "A starts the choice at the saved offset")
    for _ in range(4):
        press(sh, UP)
    check("+01:00" in last_shell_text(), "four steps up are +01:00: 15 min steps (%r)" % (last_shell_text(),))
    check(section() is None, "nothing written while choosing")
    press(sh, B)
    check(scr.edit is None and tp().PREFS.get("off") == 0 and section() is None, "B cancels, nothing written")
    press(sh, A)
    press(sh, UP)
    press(sh, UP)
    press(sh, A)
    check(section()["off"] == 30 and scr.good, "A saves 30 minutes (%r)" % (section(),))
    press(sh, A)
    for _ in range(2 + 48):
        press(sh, DOWN, 1)
    check(scr.edit == -720, "down to -12:00 (%r)" % (scr.edit,))
    press(sh, DOWN, 1)
    check(scr.edit == 840, "-12:00 wraps to +14:00 (%r)" % (scr.edit,))
    press(sh, UP, 1)
    check(scr.edit == -720, "+14:00 wraps to -12:00 (%r)" % (scr.edit,))
    press(sh, A)
    check(section()["off"] == -720, "-12:00 saved (%r)" % (section(),))
    h.down()

    h.case("format: 12h and 24h switch and save")
    sh = boot(base=(2026, 12, 9, 15, 7, 0))
    scr = page(sh, 2)
    press(sh, A)
    check(section()["h24"] is False, "12h saved (%r)" % (section(),))
    check("3:07 PM" in last_shell_text() and "12h" in last_shell_text(), "the page shows 3:07 PM (%r)"
          % (last_shell_text(),))
    press(sh, A)
    check(section()["h24"] is True and scr.good, "24h saved again (%r)" % (section(),))
    h.down()


# ---- the editor ----

def case_editor():
    h.case("editor: the manual editor works in local time and sets UTC")
    sh = boot(time={"off": 60}, base=(2026, 12, 9, 12, 0, 0))
    sets = Sets()
    try:
        page(sh)
        press(sh, A)
        scr = sh.screens["setclock"][0]
        check(sh.mode == "setclock" and scr.t == [2026, 12, 9, 13, 0, 0],
              "it opens on the local time, 13:00 at +01:00 (%r)" % (scr.t,))
        scr.t = [2030, 1, 2, 3, 4, 5]
        scr.cur = 5
        press(sh, A)
        check(sets.calls == ["2030-01-02 02:04:05"], "local 03:04:05 at +01:00 sets 02:04:05 UTC (%r)" % (sets.calls,))
        check(scr.good and "2030-01-02 03:04:05" in scr.message, "it says the local time it set (%r)" % (scr.message,))
        check(tp().PREFS.get("conf") == rtc_s() and section()["sum"] == 0, "the wearer's set confirms the clock (%r)"
              % (section(),))
        scr.cur = 0
        press(sh, B)
        check(sh.mode == "datetime", "B on the year goes back to Date & time (%r)" % sh.mode)
    finally:
        sets.undo()
    h.down()

    h.case("editor: day, month and year roll over in both directions; invalid dates are refused")
    for off, local, utc in ((840, (2030, 1, 1, 5, 0, 0), "2029-12-31 15:00:00"),
                            (-720, (2029, 12, 31, 20, 0, 0), "2030-01-01 08:00:00"),
                            (-180, (2028, 2, 28, 22, 30, 0), "2028-02-29 01:30:00"),
                            (330, (2027, 3, 1, 2, 0, 0), "2027-02-28 20:30:00"),
                            (45, (2026, 7, 1, 0, 15, 0), "2026-06-30 23:30:00")):
        sh = boot(time={"off": off})
        sets = Sets()
        try:
            page(sh)
            press(sh, A)
            scr = sh.screens["setclock"][0]
            scr.t, scr.cur = list(local), 5
            press(sh, A)
            check(sets.calls == [utc], "local %r at %+d min sets %s (%r)" % (local, off, utc, sets.calls))
        finally:
            sets.undo()
        h.down()
    for off, local, why in ((60, (2000, 1, 1, 0, 30, 0), "before 2000 in UTC"),
                            (-60, (2099, 12, 31, 23, 30, 0), "after 2099 in UTC"),
                            (60, (2027, 2, 29, 12, 0, 0), "29 February 2027"),
                            (0, (2026, 4, 31, 12, 0, 0), "31 April")):
        sh = boot(time={"off": off})
        sets = Sets()
        try:
            page(sh)
            press(sh, A)
            scr = sh.screens["setclock"][0]
            scr.t, scr.cur = list(local), 5
            press(sh, A)
            check(sets.calls == [] and not scr.good and rtc_s() is not None,
                  "%s is refused and never reaches rtc_set (%r)" % (why, sets.calls))
            check(tp().PREFS.get("conf") == 0, "a refused set confirms nothing")
        finally:
            sets.undo()
        h.down()

    h.case("editor: an unset RTC opens a default and works offline")
    sh = boot(wifi=None, rtc_status=1)
    check(sh.svc is None or sh.svc.link == 0, "no Wi-Fi file: the link stays off")
    page(sh)
    check("Clock not set" in last_shell_text(), "the page says the clock is not set (%r)" % (last_shell_text(),))
    press(sh, A)
    scr = sh.screens["setclock"][0]
    check(scr.t == [2026, 1, 1, 0, 0, 0], "the editor opens on 2026-01-01 (%r)" % (scr.t,))
    scr.t, scr.cur = [2027, 5, 6, 7, 8, 9], 5
    press(sh, A)
    check(scr.good and board.rtc()[0] == 0 and board.rtc()[1][:5] == (2027, 5, 6, 7, 8),
          "set offline (%r)" % (board.rtc(),))
    h.down()


# ---- the clock app ----

def case_clock_app():
    h.case("clock app: local time from zeniba_time, a redraw when handed, a new copy after a change")
    sh = boot(time={"off": 330}, base=(2026, 12, 9, 12, 0, 0))
    run(sh, 1500)
    text = clock_text()
    check("17:30" in text and "UTC+05:30" in text, "the clock shows local time 17:30 and UTC+05:30 (%r)" % (text,))
    mods = z.modules(FG)
    zt = mods.get("zeniba_time")
    check(zt is not None and zt.offset() == 330 and zt.h24() is True, "the foreground got zeniba_time (%r)" % (zt,))
    check(sh.logged.has("zeniba_time handed to foreground"), "the hand-over is logged")
    # An app that changes its copy changes nothing else.
    zt._off = 600
    check(tp().PREFS.get("off") == 330 and section()["off"] == 330, "an app's change to its copy stays there")
    check(not any(hasattr(zt, n) for n in ("save", "reset", "PREFS", "values", "fields")),
          "the copy has no way to write settings")
    page(sh, 1)
    press(sh, A)
    press(sh, DOWN)
    press(sh, A)
    t0 = z._ticks_ms()
    check(sh.resume(), "the held clock resumes")
    run(sh, 300)
    text = clock_text(t0)
    check("17:15" in text and "UTC+05:15" in text, "a new offset reaches the clock at once (%r)" % (text,))
    check(z.modules(FG)["zeniba_time"].offset() == 315, "the new copy says 315")
    page(sh, 2)
    press(sh, A)
    t0 = z._ticks_ms()
    sh.resume()
    run(sh, 300)
    text = clock_text(t0)
    check("PM" in text and " 5:15" in text, "12h: the clock draws 5:15 PM (%r)" % (text,))
    h.down()

    h.case("clock app: the redraw on EV_LOCALTIME, before the next tick")
    sh = boot(time={"off": 60}, base=(2026, 12, 9, 12, 0, 0))
    run(sh, 1500)
    n = len(clock_frames())
    tp().VER[0] += 1
    run(sh, 20)
    check(len(clock_frames()) > n, "a new hand-over redraws the clock within a pass (%d -> %d)"
          % (n, len(clock_frames())))
    h.down()

    h.case("clock app: rollover into the next and the previous day, month and year")
    for off, base, want in ((60, (2026, 12, 31, 23, 30, 0), ("2027-01-01", "00:30")),
                            (-720, (2026, 3, 1, 5, 0, 0), ("2026-02-28", "17:00")),
                            (840, (2028, 2, 28, 12, 0, 0), ("2028-02-29", "02:00")),
                            (-60, (2027, 1, 1, 0, 30, 0), ("2026-12-31", "23:30"))):
        sh = boot(time={"off": off}, base=base)
        run(sh, 1500)
        text = clock_text()
        check(want[0] in text and want[1] in text, "UTC %r at %+d min draws %s %s (%r)" % (base, off, want[0],
                                                                                        want[1], text))
        h.down()

    h.case("clock app: without the page it shows UTC and says so; unset stays unset")
    sh = without_page(base=(2026, 12, 9, 12, 0, 0))
    run(sh, 1500)
    text = clock_text()
    check("12:00" in text and "UTC" in text and "zeniba_time" not in z.modules(FG),
          "without the page the clock shows UTC (%r)" % (text,))
    h.down()
    sh = boot(time={"off": 60}, rtc_status=1)
    run(sh, 1500)
    check("clock not set" in clock_text(), "an unset RTC: clock not set (%r)" % (clock_text(),))
    h.down()


# ---- Sync now ----

def sync(sh, net=None):
    page(sh, 3)
    press(sh, A)


def case_sync_now():
    h.case("sync now: without Wi-Fi it asks nothing and turns nothing on")
    sh = boot(wifi=None)
    sync(sh)
    check(sh.mode == "datetime" and "Not connected" in sh.screens["datetime"][0].message,
          "offline Sync now asks nothing (%r)" % (sh.screens["datetime"][0].message,))
    import zeniba_net_device
    check((sh.svc is None or sh.svc.link == 0) and not any(e[0] == "join" for e in zeniba_net_device.log),
          "Wi-Fi stays off (%r)" % (zeniba_net_device.log,))
    h.down()

    h.case("sync now: one query, the answer as a claim, nothing written before A, utc() at A")
    sh = boot(base=(2026, 12, 9, 12, 0, 0))
    net = Net(sh, skew=95)
    sets = Sets()
    try:
        sync(sh)
        check(sh.mode == "timesync" and len(net.asked) == 1 and net.asked[0][1] == "pool.ntp.org",
              "A asks pool.ntp.org once (%r)" % (net.asked,))
        check("Asking on lab-net" in last_shell_text(), "it says which network it asks on (%r)" % (last_shell_text(),))
        check(sh.logged.has("time: asking pool.ntp.org on the saved network") and not sh.logged.has("(auto)"),
              "the log names the server and the source, manual (%r)" % (sh.logged.lines[-3:],))
        run(sh, 1000)
        text = last_shell_text()
        check("Change: +95 s" in text and "Not verified" in text and "lab-net" in text,
              "the answer shows the change, the source and that it is not verified (%r)" % (text,))
        check(sets.calls == [], "nothing written before A")
        run(sh, 10000)
        want = net.true_s()
        press(sh, A)
        check(len(sets.calls) == 1 and abs(rtc_s() - want) <= 1,
              "A writes the time at the moment of A (%r, %r)" % (sets.calls, zp().civil(want)))
        check(tp().PREFS.get("conf") == rtc_s() and tp().PREFS.get("sum") == 0, "Sync now confirms the clock")
        check("Clock set from the network" in last_shell_text(), "it says so (%r)" % (last_shell_text(),))
        check(sh.logged.has("time: sync now Clock set from the network.") and private_log(sh) == [],
              "a manual sync logs its outcome and no network name (%r)" % (private_log(sh),))
        press(sh, A)
        check(len(net.asked) == 1, "A after the set asks nothing")
        press(sh, B)
        check(sh.mode == "datetime", "B goes back to Date & time")
    finally:
        sets.undo()
    h.down()

    h.case("sync now: an unset clock and a large change are marked")
    sh = boot(rtc_status=1)
    net = Net(sh, skew=0)
    net.base = 9 * 365 * 86400
    sync(sh)
    run(sh, 1000)
    text = last_shell_text()
    check("Clock: not set" in text and "Large change" in text, "unset: Large change (%r)" % (text,))
    press(sh, A)
    check(board.rtc()[0] == 0 and abs(rtc_s() - net.true_s()) <= 1, "A sets the unset clock (%r)" % (board.rtc(),))
    h.down()
    sh = boot()
    net = Net(sh, skew=-3 * 3600)
    sync(sh)
    run(sh, 1000)
    check("Large change" in last_shell_text() and "-3h00m" in last_shell_text(), "three hours: Large change (%r)"
          % (last_shell_text(),))
    h.down()

    h.case("sync now: B and HOME cancel the query; leaving drops it; 15 s between queries")
    sh = boot()
    net = Net(sh, after=3000)
    sync(sh)
    press(sh, B)
    check(net.cancelled == 1 and sh.mode == "datetime", "B cancels the query (%d)" % net.cancelled)
    press(sh, A)
    check(sh.mode == "datetime" and "Wait 15 s" in sh.screens["datetime"][0].message and len(net.asked) == 1,
          "within 15 s it says Wait 15 s (%r)" % (sh.screens["datetime"][0].message,))
    run(sh, 15000)
    press(sh, A)
    press(sh, HOME)
    check(net.cancelled == 2 and sh.mode == "launcher", "HOME cancels the query (%d)" % net.cancelled)
    run(sh, 15000)
    sync(sh)
    sh.open_screen("settings")
    run(sh, 100)
    check(net.cancelled == 3 and tp().SYNC.q is None, "another screen drops it (%d)" % net.cancelled)
    h.down()

    h.case("sync now: an old answer, a changed link and a refused RTC write are not applied")
    sh = boot()
    net = Net(sh, skew=50)
    sets = Sets()
    try:
        sync(sh)
        run(sh, 61000)
        check(sets.calls == [] and "too old" in last_shell_text(), "an answer older than 60 s is not set (%r)"
              % (last_shell_text(),))
        press(sh, A)
        check(len(net.asked) == 2 and sets.calls == [], "A on it asks again (%r)" % (net.asked,))
        run(sh, 1000)
        import zeniba_net_device
        zeniba_net_device.RADIO["up_after"] = 2000
        sh.wifi.reconnect()
        run(sh, 3000)
        press(sh, A)
        check(sets.calls == [] and "link changed" in last_shell_text(), "a link change: not set (%r)"
              % (last_shell_text(),))
        zeniba_net_device.RADIO["up_after"] = 0
    finally:
        sets.undo()
    run(sh, 15000)
    sets = Sets(keep=False)
    try:
        net.attach(sh)
        press(sh, A)
        run(sh, 1000)
        press(sh, A)
        check(len(sets.calls) == 1 and "did not keep" in last_shell_text() and tp().PREFS.get("conf") == 0,
              "an RTC that does not keep the time is reported (%r)" % (last_shell_text(),))
    finally:
        sets.undo()
    h.down()

    h.case("sync now: a server that refuses turns auto sync off")
    sh = boot(time={"auto": True})
    net = Net(sh, code=10, detail=4)
    sync(sh)
    run(sh, 1000)
    check("bad reply" in last_shell_text() and tp().PREFS.get("auto") is False and tp().SYNC.kiss,
          "auto off after the server refuses (%r)" % (section(),))
    check(sh.logged.has("time: No time: bad reply") and private_log(sh) == [],
          "a failed manual sync logs the error and no network name (%r)" % (private_log(sh),))
    h.down()


def private_log(sh):
    """No network name in any time log line."""
    return [s for s in sh.logged.lines if "lab-net" in s or "home-net" in s]


# ---- auto sync ----

def confirmed(sh, **time):
    """A clock the wearer confirmed now, and auto sync on."""
    rec = {"auto": True, "conf": rtc_s()}
    rec.update(time)
    return rec


def case_auto():
    h.case("auto: off by default; no query in two days")
    sh = boot()
    net = Net(sh)
    tp().confirm(sh)
    for _ in range(4):
        jump(sh, 12 * HOUR)
    check(net.asked == [], "auto sync is off by default: no query (%r)" % (net.asked,))
    h.down()

    h.case("auto: no query until the wearer confirms the clock")
    sh = boot(time={"auto": True})
    net = Net(sh)
    jump(sh, 2 * HOUR)
    check(net.asked == [] and not sh.logged.has("(auto)"), "no query until the wearer confirms (%r)" % (net.asked,))
    scr = page(sh, 4)
    press(sh, A)
    check(section()["auto"] is False, "A turns it off")
    press(sh, A)
    check(section()["auto"] is True and "Set or sync the clock once" in scr.message,
          "turning it on says the clock needs confirming first (%r)" % (scr.message,))
    jump(sh, 2 * HOUR)
    check(net.asked == [], "still no query")
    h.down()

    h.case("auto: a small correction once a day, counted; the 300 s total waits for the wearer")
    sh = boot(base=(2026, 12, 9, 12, 0, 0))
    tp().PREFS.save(**confirmed(sh))
    net = Net(sh, skew=30)
    run(sh, 6000)
    check(len(net.asked) == 1, "one query on the saved network (%r)" % (net.asked,))
    run(sh, 1000)
    check(abs(rtc_s() - net.true_s()) <= 1 and section()["sum"] == 31, "+30 s applied, counted with a second for the save (%r)" % (section(),))
    check(section()["last"] > 0 and "Auto sync: +30 s" in tp().SYNC.note, "noted (%r)" % (tp().SYNC.note,))
    check(sh.logged.has("time: asking pool.ntp.org on the saved network (auto)") and sh.logged.has("time: Auto sync: +30 s")
          and private_log(sh) == [], "an automatic sync logs source and outcome, no network name (%r)" % (private_log(sh),))
    jump(sh, 23 * HOUR)
    check(len(net.asked) == 1, "no second query within 24 h (%r)" % (len(net.asked),))
    net.base += 100
    jump(sh, 1 * HOUR + 60000)
    check(len(net.asked) == 2 and section()["sum"] == 132, "the next day: +100 s, 132 in all (%r)" % (section(),))
    net.base += 120
    jump(sh, DAY)
    check(len(net.asked) == 3 and section()["sum"] == 252, "+120 s counts 120, the step limit: 252 in all (%r)" % (section(),))
    before = rtc_s()
    net.base += 60
    jump(sh, DAY)
    check(len(net.asked) == 4 and section()["sum"] == 252 and abs(rtc_s() - DAY // 1000 - 6 - before) <= 2,
          "corrections past 300 s in total wait for the wearer (%r)" % (section(),))
    check("Use Sync now" in tp().SYNC.note, "the page says so (%r)" % (tp().SYNC.note,))
    sh = reboot(sh)
    net = Net(sh, skew=10)
    jump(sh, 2 * HOUR)
    check(net.asked == [] and not sh.logged.has("(auto)"), "after a reboot within 24 h no query (%r)" % (net.asked,))
    h.down()

    h.case("auto: one correction over 120 s, a slow reply, a stale or unset clock wait for the wearer")
    sh = boot()
    tp().PREFS.save(**confirmed(sh))
    net = Net(sh, skew=121)
    before = rtc_s()
    run(sh, 7000)
    check(len(net.asked) == 1 and abs(rtc_s() - 7 - before) <= 1 and section()["sum"] == 0,
          "a 121 s correction waits for the wearer (%r)" % (tp().SYNC.note,))
    h.down()
    sh = boot()
    tp().PREFS.save(**confirmed(sh))
    net = Net(sh, skew=20, rtt=1001)
    before = rtc_s()
    run(sh, 7000)
    check(len(net.asked) == 1 and abs(rtc_s() - 7 - before) <= 1 and "slow" in tp().SYNC.note,
          "a slow reply is not applied (%r)" % (tp().SYNC.note,))
    h.down()
    sh = boot()
    tp().PREFS.save(**confirmed(sh))
    net = Net(sh, skew=20)
    sets = Sets(keep=False)
    try:
        run(sh, 1000)
        check(len(sets.calls) == 1 and section()["sum"] == 21 and "did not keep" in tp().SYNC.note,
              "an automatic write the RTC does not keep is reported and still counted (%r %r)"
              % (tp().SYNC.note, section()))
    finally:
        sets.undo()
    h.down()
    sh = boot(rtc_status=1, time={"auto": True, "conf": 5})
    net = Net(sh)
    jump(sh, HOUR)
    check(net.asked == [], "an unset clock: no automatic query (%r)" % (net.asked,))
    h.down()

    h.case("auto: not during a trial join, not on another network, not during a transfer")
    sh = boot()
    tp().PREFS.save(**confirmed(sh))
    sh.wifi.join_network("trial-net", "synthetic-key-2")
    net = Net(sh, skew=10)
    run(sh, 1000)
    check(sh.wifi.status()["source"] in ("trial", "once"), "a trial join (%r)" % (sh.wifi.status()["source"],))
    jump(sh, HOUR)
    check(net.asked == [], "no query during a trial join (%r)" % (net.asked,))
    h.down()
    sh = boot()
    tp().PREFS.save(**confirmed(sh))
    net = Net(sh, skew=10)
    real = sh.svc.live_transfers
    sh.svc.live_transfers = lambda: 1
    jump(sh, HOUR)
    check(net.asked == [], "no query while a transfer runs (%r)" % (net.asked,))
    sh.svc.live_transfers = real
    net.after = 2000
    run(sh, 6000)
    check(len(net.asked) == 1, "asked once the transfer ended")
    sh.svc.live_transfers = lambda: 1
    before = rtc_s()
    run(sh, 3000)
    check(abs(rtc_s() - 3 - before) <= 1 and "transfer" in tp().SYNC.note,
          "a transfer that started during the query: not applied (%r)" % (tp().SYNC.note,))
    h.down()

    h.case("auto: a link change during the query, a failure and a refusal")
    sh = boot()
    tp().PREFS.save(**confirmed(sh))
    net = Net(sh, skew=10, after=3000)
    run(sh, 100)
    check(len(net.asked) == 1, "asked")
    import zeniba_net_device
    zeniba_net_device.RADIO["up_after"] = 3000
    sh.wifi.reconnect()
    before = rtc_s()
    run(sh, 4000)
    zeniba_net_device.RADIO["up_after"] = 0
    check(abs(rtc_s() - 4 - before) <= 1 and "link changed" in tp().SYNC.note,
          "a link change during the query: not applied (%r)" % (tp().SYNC.note,))
    h.down()
    sh = boot()
    tp().PREFS.save(**confirmed(sh))
    net = Net(sh, code=3)
    for _ in range(12):
        jump(sh, HOUR)
    check(len(net.asked) == 1 and "DNS" in tp().SYNC.note, "a failure is not retried within the day (%r)"
          % (net.asked,))
    check(sh.logged.has("time: asking pool.ntp.org on the saved network (auto)")
          and sh.logged.has("time: Auto sync: DNS failed.") and private_log(sh) == [],
          "a failed automatic sync logs source and error, no network name (%r)" % ([l for l in sh.logged.lines if l.startswith("time")],))
    h.down()
    sh = boot()
    tp().PREFS.save(**confirmed(sh))
    net = Net(sh, code=10, detail=4)
    for _ in range(3):
        jump(sh, DAY)
    check(len(net.asked) == 1 and tp().PREFS.get("auto") is False and section()["auto"] is False,
          "auto off after the server refuses: one query in three days (%r)" % (net.asked,))
    h.down()

    h.case("auto: turning it off cancels a running query")
    sh = boot()
    tp().PREFS.save(**confirmed(sh))
    net = Net(sh, after=10000)
    run(sh, 100)
    check(len(net.asked) == 1, "asked")
    tp().PREFS.save(auto=False)
    run(sh, 100)
    check(net.cancelled == 1 and tp().SYNC.q is None, "turning auto off cancels it (%d)" % net.cancelled)
    h.down()


class Writes:
    """zeniba_device's file writes, counted; fail=OSError makes each raise,
    after=f runs f once a write has succeeded."""

    def __init__(self, fail=None, after=None):
        self.dev = sys.modules["zeniba_device"]
        self.real, self.fail, self.after, self.calls = self.dev._write, fail, after, 0
        self.dev._write = self

    def __call__(self, rec):
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        self.real(rec)
        if self.after is not None:
            self.after()

    def undo(self):
        self.dev._write = self.real


def store(rec):
    with open(FILE, "w") as f:
        f.write(json.dumps(rec))


def case_auto_storage():
    h.case("auto: an unwritable file: not asked, no write loop, asked after a reboot that can write")
    sh = boot()
    tp().PREFS.save(**confirmed(sh))
    net = Net(sh, skew=30)
    w = Writes(fail=OSError(28))
    try:
        run(sh, 6000)
        check(net.asked == [] and w.calls == 1 and "not asked" in tp().SYNC.note,
              "an unwritable file: not asked (%r %d)" % (tp().SYNC.note, w.calls))
        for _ in range(6):
            jump(sh, 3 * HOUR)
        check(net.asked == [] and w.calls == 1, "no write loop: one attempt in a day (%d)" % w.calls)
    finally:
        w.undo()
    sh = reboot(sh, net={"skew": 30})
    run(sh, 6000)
    check(len(NET[0].asked) == 1 and section()["sum"] == 31, "after a reboot that can write it asks (%r)"
          % (section(),))
    h.down()

    h.case("auto: a budget that cannot be saved (file at 2,048 bytes): the clock unchanged, also after a reboot")
    sh = boot()
    now = rtc_s()
    sec = {"off": 0, "h24": True, "auto": True, "conf": now - 5 * DAY // 1000, "sum": 0, "last": now - 2 * DAY // 1000}
    rec = {"v": 1, "time": sec, "pad": ""}
    rec["pad"] = "x" * (2048 - len(json.dumps(rec)))
    store(rec)
    check(len(json.dumps(rec)) == 2048, "the file is at the limit (%d)" % len(json.dumps(rec)))
    sh = reboot(sh, net={"skew": 30})
    net = NET[0]
    before = rtc_s() - 1
    run(sh, 7000)
    check(len(net.asked) == 1 and section()["last"] > sec["last"], "the attempt is recorded at the same size")
    check(abs(rtc_s() - 7 - before) <= 1 and section()["sum"] == 0 and "not applied" in tp().SYNC.note,
          "a budget that cannot be saved: the clock unchanged (%r)" % (tp().SYNC.note,))
    sh = reboot(sh, net={"skew": 30})
    jump(sh, 2 * HOUR)
    check(NET[0].asked == [] and section()["sum"] == 0, "after a reboot: nothing counted, no query within the day")
    h.down()

    h.case("auto: the budget is read from the file, not from memory")
    sh = boot()
    tp().PREFS.save(**confirmed(sh))
    net = Net(sh, skew=30, after=1000)
    before = rtc_s()
    run(sh, 100)
    check(len(net.asked) == 1, "asked")
    # Another writer, between the query and its answer.
    rec = stored()
    rec["time"]["sum"] = 290
    store(rec)
    run(sh, 6900)
    check(len(net.asked) == 1 and abs(rtc_s() - 7 - before) <= 1 and section()["sum"] == 290,
          "the budget is read from the file: 290 + 30 waits (%r)" % (section(),))
    h.down()

    h.case("auto: a transfer that starts during the budget save: counted, not applied")
    sh = boot()
    tp().PREFS.save(**confirmed(sh))
    net = Net(sh, skew=30, after=1000)
    run(sh, 100)
    check(len(net.asked) == 1, "asked")
    w = Writes(after=lambda: setattr(sh.svc, "live_transfers", lambda: 1))
    before = rtc_s()
    try:
        run(sh, 1500)
    finally:
        w.undo()
    check(w.calls == 1 and section()["sum"] == 31 and abs(rtc_s() - 1 - before) <= 1 and "transfer" in tp().SYNC.note,
          "a transfer that starts during the budget save: counted, not applied (%r %r)" % (tp().SYNC.note, section()))
    h.down()

    h.case("auto: turned off in the same pass as the reply: not applied")
    sh = boot()
    tp().PREFS.save(**confirmed(sh))
    net = Net(sh, skew=30, after=1000)
    run(sh, 100)
    check(len(net.asked) == 1, "asked")
    tp().PREFS.save(auto=False)
    z._advance(1000)
    before = rtc_s()
    sh.step()
    check(rtc_s() == before and tp().SYNC.q is None and "cancelled" in tp().SYNC.note,
          "auto off in the same pass as the reply: not applied (%r)" % (tp().SYNC.note,))
    h.down()

    h.case("auto: a confirmation or an Off that is not saved pauses auto sync for the boot")
    sh = boot()
    tp().PREFS.save(**confirmed(sh, last=rtc_s()))
    net = Net(sh, skew=30)
    page(sh)
    press(sh, A)
    scr = sh.screens["setclock"][0]
    scr.t[4], scr.cur = 30, 5
    w = Writes(fail=OSError(28))
    try:
        press(sh, A)
    finally:
        w.undo()
    check(w.calls == 1 and tp().rtc_now(board) // 60 % 60 == 30, "the clock is set, the confirmation not saved (%r)"
          % (scr.message,))
    check(not scr.good and scr.message == "Clock set. Auto sync paused: the confirmation was not saved.",
          "the editor says the confirmation was not saved (%r)" % (scr.message,))
    page(sh, 4)
    check(focus_text(sh) == "Paused", "the page says Paused (%r)" % (last_shell_text(),))
    jump(sh, DAY + HOUR)
    check(net.asked == [], "a confirmation that is not saved pauses auto sync (%r)" % (net.asked,))
    h.down()
    sh = boot()
    tp().PREFS.save(**confirmed(sh, last=rtc_s()))
    net = Net(sh, skew=30)
    page(sh, 4)
    w = Writes(fail=OSError(28))
    try:
        press(sh, A)
    finally:
        w.undo()
    scr = sh.screens["datetime"][0]
    check(not scr.good and section()["auto"] is True and tp().SYNC.hold, "Off not saved (%r)" % (scr.message,))
    jump(sh, DAY + HOUR)
    check(net.asked == [], "Off that is not saved still stops auto sync (%r)" % (net.asked,))
    press(sh, A)
    check(section()["auto"] is False and not tp().SYNC.hold, "Off saved on the next try")
    h.down()


def case_auto_counted():
    h.case("auto: the correction written is never more than the one counted")
    for skew, grow, sum0, applied, counted, name in (
            (30, 1, 0, True, 31, "+30 s grows by 1 s in the save: within the second counted"),
            (30, 2, 0, False, 31, "+30 s grows by 2 s in the save: not applied, 31 counted"),
            (120, 0, 0, True, 120, "+120 s: 120 counted, the step limit"),
            (120, 1, 0, False, 120, "+120 s grows to 121 s in the save: not applied"),
            (20, 0, 280, True, 300, "280 + 20 s: 300 counted, the total limit"),
            (20, 1, 280, False, 300, "280 + 20 s grows to 21 s in the save: not applied")):
        sh = boot()
        tp().PREFS.save(**confirmed(sh, sum=sum0))
        net = Net(sh, skew=skew, after=1000)
        run(sh, 100)
        once = [grow]

        def later():
            net.base += once[0]
            once[0] = 0

        w = Writes(after=later)
        before = rtc_s()
        try:
            run(sh, 1500)
        finally:
            w.undo()
        moved = rtc_s() - 1 - before
        ok = (abs(moved - skew - grow) <= 1) if applied else (abs(moved) <= 1 and "grew" in tp().SYNC.note)
        check(len(net.asked) == 1 and w.calls == 1 and section()["sum"] == counted and ok,
              "%s (%r %r %d)" % (name, tp().SYNC.note, section(), moved))
        h.down()

    h.case("auto: a read that fails keeps the offset in use and asks nothing")
    sh = boot(time={"off": 330, "auto": True, "conf": 3})
    dev = sys.modules["zeniba_device"]
    real = dev._read

    def broken():
        raise OSError(5)

    net = Net(sh, skew=30)
    dev._read = broken
    try:
        jump(sh, DAY + HOUR)
    finally:
        dev._read = real
    check(net.asked == [] and "unreadable" in tp().SYNC.note, "a read that fails: not asked (%r)" % (tp().SYNC.note,))
    check(tp().PREFS.get("off") == 330 and tp().PREFS.get("auto") is True,
          "a read that fails keeps the offset in use (%r)" % (tp().PREFS.values,))
    h.down()


def focus_text(sh):
    scr = sh.screens["datetime"][0]
    return scr.rows(sh)[scr.sel][1]


def case_reset():
    h.case("reset(): the defaults, the RTC untouched, the other sections kept")
    sh = boot(time={"off": 120, "h24": False, "auto": True, "conf": 3})
    tp().PREFS.save()
    rec = stored()
    rec["power"] = {"rear": 1}
    with open(FILE, "w") as f:
        f.write(json.dumps(rec))
    before = board.rtc()
    tp().reset(sh)
    check(stored() == {"v": 1, "power": {"rear": 1}}, "reset() removes the time section (%r)" % (stored(),))
    check(tp().PREFS.get("off") == 0 and tp().PREFS.get("auto") is False and board.rtc()[1][:4] == before[1][:4],
          "defaults in use, the clock kept")
    h.down()


case_page()
case_offset()
case_editor()
case_clock_app()
case_sync_now()
case_auto()
case_auto_storage()
case_auto_counted()
case_reset()
h.finish("timepage")

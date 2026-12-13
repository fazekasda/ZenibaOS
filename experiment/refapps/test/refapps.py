# SPDX-License-Identifier: Apache-2.0
#
# U04 fixture: the reference apps, the network facade, screen off and sleep
# (docs/reference-apps.md).
#
#   micropython -X heapsize=96M refapps.py <src> <fakes> <volumes test dir>
#
# <src>/apps holds the repository's apps/clock and apps/minutely. Prints
# "refapps: ok".
import sys

import shellkit
import zeniba_ipc as ipc
from shellkit import (A, B, BASE, DOWN, FG, HELD, HOME, RUNNING, UP, WIFI, WK, board, check,  # noqa: F401
                      clock_seconds, dev, disk_boot, h, last_shell_text, press, rp2, run, select, shell, stuck,
                      volume, z, zdc)

# The boot unmounts the host root, so the shell cannot import a module from
# <src> later: shellkit.boot() imports the names in EXTRA fresh, before that.
TASK_MODULES = ("zeniba_netapi", "zeniba_power")
shellkit.EXTRA = shellkit.EXTRA + TASK_MODULES

SRC = sys.argv[1]


def _read(rel):
    with open(SRC + "/" + rel, "rb") as f:
        return f.read()


# Read now, while the host root is still mounted.
REF = {
    "apps/clock/main.py": _read("apps/clock/main.py"),
    "apps/minutely/app.json": _read("apps/minutely/app.json"),
    "apps/minutely/worker.py": _read("apps/minutely/worker.py"),
}


def case_attach():
    h.case("attach: zeniba_netapi and zeniba_power attach; rows 300 and 310")
    volume(BASE, selection=("clock", None))
    sh = shell()
    check("zeniba_netapi" in sh.extensions and "zeniba_power" in sh.extensions,
          "both extensions attached (%r)" % (sh.extensions,))
    labels = [r[2] for r in sh.rows]
    check(labels == ["Screen off", "Sleep", "USB disk mode", "Storage and recovery"], "rows in order (%r)" % (labels,))
    check(board._state["backlight"] == 128, "attach sets the backlight to 128 (%r)" % (board._state["backlight"],))


def case_backlight_boot_paths():
    h.case("backlight: 128 from attach; recovery keeps the board's level; a failed display is left alone")
    volume(BASE, selection=("clock", None))
    sh = shell()
    run(sh, 500)
    check(board._state["backlight"] == 128, "after an ordinary boot the backlight is 128 (%r)" % (board._state["backlight"],))
    # A soft reset: board.init() puts the boot level back, attach lowers it again.
    sh = shell()
    check(board._state["backlight"] == 128,
          "after a second boot the backlight is 128 again (%r)" % (board._state["backlight"],))
    # The recovery gesture attaches no extension: the board's level stays.
    sh = shell(held=0x04)
    check(sh.mode == "recovery" and "zeniba_power" not in sh.extensions, "the gesture opens recovery without extensions")
    check(board._state["backlight"] == 230, "recovery keeps the board's level 230 (%r)" % (board._state["backlight"],))
    # A display that failed to start: the shell draws nothing, and attach
    # does not touch the backlight either.
    levels = []
    real = board.backlight

    def spy(level):
        levels.append(level)
        return real(level)

    board.backlight = spy
    try:
        sh = shell(display_status=3)
        check(not sh.display_ok and "zeniba_power" in sh.extensions, "the display failed; zeniba_power attached")
        check(levels == [], "no backlight call when the display failed (%r)" % (levels,))
    finally:
        board.backlight = real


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


def case_install():
    h.case("install: the reference apps copied in USB disk mode, then eject and an ordinary boot")
    base = dict((k, v) for k, v in BASE.items() if not k.startswith("apps/clock/"))
    volume(base)
    sh = shell()
    check(sh.mode == "launcher" and sh.catalog.get("clock") is None, "no clock before the install")
    check(select(sh, "USB disk mode"), "USB disk mode listed")
    try:
        press(sh, A)
        check(False, "disk mode did not reset")
    except SystemExit:
        pass
    check(zdc._sim_log()[3] == 1, "one disk-mode reset requested (%r)" % (zdc._sim_log(),))
    h.down()
    d = disk_boot()
    check(d is not None and zdc.state() == zdc.EXPORTED, "the disk-mode boot exports the public volume")
    host_write(REF)
    zdc._sim_eject()
    check(zdc.state() == zdc.EJECTED, "the host ejected the drive")
    sh = shell()
    clock = sh.catalog.get("clock")
    mn = sh.catalog.get("minutely")
    check(clock is not None and clock.can_foreground(), "clock is installed as a foreground app")
    check(mn is not None and mn.can_worker() and mn.service == "minutely",
          "minutely is installed as a worker with service minutely (%r)" % (mn,))
    with open("/system/apps/minutely/worker.py", "rb") as f:
        check(f.read() == REF["apps/minutely/worker.py"], "the installed worker is byte-identical")


def case_offline():
    h.case("clock-only boot offline: no wifi.json, worker None")
    files = dict(BASE)
    files.update(REF)
    volume(files, selection=("clock", None))
    sh = shell()
    t0 = z._ticks_ms()
    run(sh, 3200)
    check(len(clock_seconds(since=t0)) >= 3, "the reference clock draws the RTC time (%r)" % (clock_seconds(since=t0),))
    check(z.occupant(WK) == 0, "the worker slot stays free")
    check(not any(e[0] == "join" for e in dev.log), "no Wi-Fi join")
    check(sh.svc is None or sh.svc.link == 0, "the link stays off")


# A worker that opens one GET on EV_NET (0x4E10), reads it on EV_READABLE
# (0x4E01) and records the result on EV_END (0x4E02).
NETW = b"""OUT = {"code": None, "body": b"", "t": []}
T = [None]


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    if kind == 0x4E10:
        import zeniba_net
        OUT["t"].append(zeniba_net.ticks_ms())
        T[0] = zeniba_net.open("https://example.com/")
    elif kind == 0x4E01:
        buf = bytearray(64)
        n = T[0].readinto(buf)
        OUT["body"] += bytes(buf[:n])
    elif kind == 0x4E02:
        OUT["code"] = T[0].result()
        T[0].close()
"""


def case_facade():
    h.case("netapi: zeniba_net arrives with EV_NET once the worker runs and the service exists")
    files = dict(BASE)
    files.update({"apps/netw/app.json": b'{"worker": "w.py"}', "apps/netw/w.py": NETW})
    volume(files, selection=("clock", "netw"), wifi=WIFI)
    dev.requests[:] = []
    dev.HTTP.update(delay_ms=200, status=200, body=b"minutely ok")
    sh = shell()
    import zeniba_netapi as na

    run(sh, 3000)
    out = z.modules(WK)["w"].OUT
    check(na.INJECTED == [z.occupant(WK)], "the worker got the facade once (%r)" % (na.INJECTED,))
    check(len(out["t"]) == 1 and dev.requests and dev.requests[0] >= out["t"][0],
          "no request before EV_NET (%r %r)" % (out["t"], dev.requests))
    check(out["code"] is not None and out["code"][0] == 0 and out["body"] == b"minutely ok",
          "the worker's transfer ends OK (%r)" % (out,))
    check(len(dev.requests) == 1, "exactly one request (%r)" % (dev.requests,))


def case_offline_no_facade():
    h.case("clock-only boot offline: no facade handed out, no request")
    files = dict(BASE)
    files.update(REF)
    volume(files, selection=("clock", None))
    dev.requests[:] = []
    sh = shell()
    import zeniba_netapi as na

    run(sh, 3000)
    check(na.INJECTED == [] and dev.requests == [], "nothing handed out, nothing requested")


# A foreground client of service "minutely": A asks for "latest", B for
# "next" (answered after the next completed fetch).
PEEK = b"""import zeniba_ipc as ipc
OUT = []


def cb(ctx, rid, status, value):
    OUT.append((status, value))


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    if kind == 0x4201 and arg & 0x10:
        ipc.request("minutely", "latest", cb, 1000)
    if kind == 0x4201 and arg & 0x08:
        ipc.request("minutely", "next", cb, 60000)
"""


def boot_minutely(selection=("clock", "minutely"), ref_clock=True, delay_ms=200, extra=None):
    """Boots with Wi-Fi, the minutely worker and PEEK; the reference clock
    unless ref_clock is False (then shellkit's clock, which records button
    events in OUT[2]). extra holds more volume files, e.g. a url.txt for
    apps/minutely."""
    files = dict(BASE)
    files.update(REF if ref_clock else dict((k, v) for k, v in REF.items() if not k.startswith("apps/clock/")))
    if extra:
        files.update(extra)
    files["apps/peek/main.py"] = PEEK
    volume(files, selection=selection, wifi=WIFI)
    dev.requests[:] = []
    dev.HTTP.update(delay_ms=delay_ms, status=200, body=b"minutely ok")
    sh = shell()
    import zeniba_power as zp

    zp._sleep = lambda ms: None  # no real waits on the host; cases that count waits patch again
    return sh


def long_run(sh, ms):
    """run() in one-minute chunks, dropping the recorded frames between
    chunks: the board stand-in keeps every frame, and ten virtual minutes
    of clock frames fragment the 96 MB host heap."""
    import gc

    while ms > 0:
        step = min(ms, 60000)
        run(sh, step)
        ms -= step
        del board._state["frames"][:]
        gc.collect()


def worker_mod():
    return z.modules(WK)["worker"]

def case_rate():
    h.case("minutely: at most one request per monotonic minute over 10 virtual minutes")
    sh = boot_minutely()
    long_run(sh, 600000)
    w = worker_mod()
    starts = list(w.STARTS)
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    check(9 <= len(starts) <= 10, "at most 10 requests in 10 virtual minutes, about one a minute (%d)" % len(starts))
    check(len(dev.requests) == len(starts), "each start reached the server once (%d)" % len(dev.requests))
    check(gaps and min(gaps) >= 60000, "request starts at least 60,000 ms apart (min %r)" % (min(gaps) if gaps else None,))
    check(w.LATEST["seq"] >= len(starts) - 1 and w.LATEST["status"] == 0, "the requests ended OK (%r)" % (w.LATEST,))


def case_block():
    h.case("minutely: a 3-minute block produces exactly one follow-up request")
    sh = boot_minutely()
    long_run(sh, 70000)
    w = worker_mod()
    t0 = z._ticks_ms()
    z._advance(180000)
    long_run(sh, 59000)
    after = [t - t0 for t in w.STARTS if t >= t0]
    check(len(after) == 1, "a 3-minute block produces exactly one follow-up request (%r)" % (after,))
    long_run(sh, 70000)
    after = [t - t0 for t in w.STARTS if t >= t0]
    gaps = [b - a for a, b in zip(after, after[1:])]
    check(len(after) >= 2 and min(gaps) >= 60000, "later requests stay a minute apart (%r)" % (after,))


def case_worker_timeout():
    h.case("minutely: a request with no reply times out and the next one starts a minute after the last")
    sh = boot_minutely(delay_ms=90000)
    long_run(sh, 30000)
    w = worker_mod()
    check(w.LATEST["status"] == 9 and w.S["t"] is None, "the silent request ended with ERR_TIMEOUT (%r)" % (w.LATEST,))
    n = len(w.STARTS)
    long_run(sh, 40000)
    check(len(w.STARTS) == n + 1 and w.STARTS[-1] - w.STARTS[-2] >= 60000, "the next request starts a minute after the last start (%r)" % (w.STARTS,))


def case_worker_no_overlap():
    h.case("minutely: no second request while one is in flight")
    sh = boot_minutely(delay_ms=10000)
    run(sh, 3000)
    w = worker_mod()
    live = w.S["t"]
    check(live is not None, "a request is in flight")
    n = len(w.STARTS)
    w.S["last"] = w.S["last"] - 61000  # a minute is due
    try:
        w.fetch()
    except Exception:
        pass
    check(len(w.STARTS) == n and w.S["t"] is live, "never two requests in flight (%d starts, was %d)" % (len(w.STARTS), n))


def case_worker_http_error():
    h.case("minutely: an HTTP error status is reported, not success")
    sh = boot_minutely()
    dev.HTTP["status"] = 500
    try:
        run(sh, 5000)
        w = worker_mod()
        check(w.LATEST["seq"] >= 1 and w.LATEST["status"] == 11, "an HTTP 500 is reported as ERR_HTTP (%r)" % (w.LATEST,))
    finally:
        dev.HTTP["status"] = 200


def case_worker_open_fails():
    h.case("minutely: a failed open is reported and the next try waits a minute")
    # shellkit.boot() pops and re-imports EXTRA, so bind and patch only
    # after the boot: the Facade class the hand-over uses is this fresh one.
    sh = boot_minutely()
    import zeniba_netapi as na

    def refuse(self, url, deadline_ms=0, idle_ms=0):
        raise OSError(12)

    orig = na.Facade.open
    na.Facade.open = refuse
    try:
        run(sh, 3000)
        w = worker_mod()
        check(w.LATEST["seq"] >= 1 and w.LATEST["status"] == -1, "a failed open is reported as status -1 (%r)" % (w.LATEST,))
        long_run(sh, 65000)
        s = list(w.STARTS)
        check(len(s) >= 2 and s[1] - s[0] >= 60000, "the next try starts a minute after the failed one (%r)" % (s,))
    finally:
        na.Facade.open = orig


def open_spy():
    """Patches the freshly imported Facade.open to record the URL of every
    request, and returns (spy urls list, restore callable)."""
    import zeniba_netapi as na

    urls = []
    orig = na.Facade.open

    def spy(self, *a, **kw):
        urls.append(a[0] if a else kw.get("url"))
        return orig(self, *a, **kw)

    na.Facade.open = spy

    def restore():
        na.Facade.open = orig

    return urls, restore


def case_url_default():
    h.case("minutely: with no url.txt the built-in URL is fetched")
    sh = boot_minutely()
    urls, restore = open_spy()
    try:
        run(sh, 3000)
        w = worker_mod()
        check(w.S["url"] == "https://example.com/" and not w.S["url_bad"], "the built-in URL is kept (%r)" % (w.S["url"],))
        check(urls == ["https://example.com/"] and w.LATEST["status"] == 0,
              "the fetch uses the built-in URL (%r, %r)" % (urls, w.LATEST))
    finally:
        restore()


def case_url_file():
    h.case("minutely: a valid url.txt overrides the URL, newline included")
    sh = boot_minutely(extra={"apps/minutely/url.txt": b"https://zeniba.example/day\n"})
    urls, restore = open_spy()
    try:
        run(sh, 3000)
        w = worker_mod()
        check(w.S["url"] == "https://zeniba.example/day" and not w.S["url_bad"],
              "the file's URL replaces the built-in one (%r)" % (w.S["url"],))
        check(urls == ["https://zeniba.example/day"] and w.LATEST["status"] == 0 and len(dev.requests) == 1,
              "the fetch goes to the file's URL once (%r, %r)" % (urls, w.LATEST))
    finally:
        restore()


def case_url_invalid():
    h.case("minutely: an invalid url.txt makes no request and reports status -1 as the latest")
    sh = boot_minutely(extra={"apps/minutely/url.txt": b"http://example.com/\n"})
    long_run(sh, 70000)  # several polls and due minutes pass
    w = worker_mod()
    check(w.S["url_bad"] and w.S["url"] == "https://example.com/", "the file is marked invalid (%r)" % (w.S,))
    check(dev.requests == [] and w.STARTS == [], "no request with an invalid url.txt (%r)" % (dev.requests,))
    check(w.LATEST["seq"] == 1 and w.LATEST["status"] == -1,
          "the failure is the latest status, reported once (%r)" % (w.LATEST,))
    check(w.S["ticks"] >= 13, "the poll schedule still runs, only the fetch is stopped (%d)" % (w.S["ticks"],))

    sh = boot_minutely(extra={"apps/minutely/url.txt": b"x" * 65537})
    run(sh, 6000)
    w = worker_mod() if z.occupant(WK) else None
    check(w is not None and w.LATEST["status"] == -1 and w.LATEST["seq"] == 1 and not dev.requests,
          "a file over the loader limit leaves the worker alive with one failure and no request")


def case_url_validation():
    h.case("minutely: valid_url accepts one ASCII https URL up to 256 bytes with one trailing newline")
    sh = boot_minutely()
    w = worker_mod()
    good = [b"https://example.com/", b"https://example.com/\n", b"https://example.com/\r\n",
            b"https://e.co", b"https://example.com/x?y=1&z=2#f", b"https://" + b"a" * 248]
    for g in good:
        check(w.valid_url(g) is not None, "valid url.txt accepted: %r" % (g,))
    check(w.valid_url(b"https://e.co\n") == "https://e.co", "the accepted URL is the bytes without the newline")
    bad = [b"", b"\n", b"https://", b"http://example.com/", b"ftp://example.com/", b"example.com/",
           b"HTTPS://example.com/", b"https://example.com/a\nb", b"https://example.com/a\n\n",
           b"  https://example.com/", b"https://example.com/ ", b"https://exa mple.com/",
           b"https://example.com/\t", b"https://example.com/\x00", b"https://example.com/\x7f",
           b"https://ex\xe4mple.com/", b"https://" + b"a" * 249, b"https://example.com/\r\r"]
    for b in bad:
        check(w.valid_url(b) is None, "invalid url.txt rejected: %r" % (b,))


def case_worker_waiters():
    h.case("minutely: at most WAITING_MAX = 4 waiting 'next' requests, cleared after each fetch")
    sh = boot_minutely(selection=("peek", "minutely"))
    # The IPC fake allows OUTSTANDING = 4 requests per client, so a fifth
    # "next" from PEEK never reaches the worker: the cap is exercised by
    # calling on_request directly with a stub that records the replies.
    # The presses come after 12 s so their 60 s timeouts land after the
    # next fetch, and the list is cleared by the real fetch rather than by
    # the timeouts or by tick()'s early reply. The presses wait five more
    # seconds: they park at three polls, so the early reply needs 11 polls
    # and lands at about 70 s, after the fetch (about 65 s) and its clear.
    # The run ends at about 67 s, between the fetch's clear and the early
    # reply, so the check sees the fetch's clear and not tick()'s rebuild.
    run(sh, 12000)
    w = worker_mod()
    calls = []

    class _Record(object):
        def reply(self, rid, value):
            calls.append(rid)

    real_ipc = w.ipc
    w.ipc = _Record()
    try:
        for i in range(5):
            w.on_request(None, 100 + i, "next")
        check(len(w.S["waiting"]) == 4 and calls == [104],
              "the fifth 'next' is answered at once, four wait (%d replies, %d waiting)" % (len(calls), len(w.S["waiting"])))
    finally:
        w.ipc = real_ipc
    del w.S["waiting"][:]
    run(sh, 5000)
    out = z.modules(FG)["main"].OUT
    n0 = len(out)
    seq_before = w.LATEST["seq"]
    for _ in range(4):
        press(sh, B)
        run(sh, 50)
    long_run(sh, 50000)
    check(w.S["waiting"] == [], "the waiting list is empty after the next fetch (%r)" % (w.S["waiting"],))
    check(len(out) == n0 + 4 and all(st == 0 for st, _ in out[n0:]),
          "each waiting request got exactly one OK reply (%d)" % (len(out) - n0,))
    check(all(v["seq"] > seq_before for st, v in out[-4:]),
          "every waiter got the fetch that ended after it parked (%r)" % (out[-4:],))


def case_worker_next_before_timeout():
    h.case("minutely: a parked 'next' is answered with LATEST after NEXT_POLLS polls, before the 60 s IPC timeout")
    sh = boot_minutely(selection=("peek", "minutely"))
    run(sh, 5050)  # just after the 5 s poll; the first fetch has ended
    w = worker_mod()
    out = z.modules(FG)["main"].OUT
    seq0 = w.LATEST["seq"]
    check(seq0 >= 1 and w.S["t"] is None, "the first fetch has ended (%r)" % (w.LATEST,))
    press(sh, B)
    run(sh, 50)
    n0 = len(out)
    check(len(w.S["waiting"]) == 1, "the 'next' is parked (%r)" % (w.S["waiting"],))
    long_run(sh, 49900)  # about 55 s virtual: 50 s after parking
    check(len(out) == n0, "a parked next is not answered before 50 s (%r)" % (out[n0:],))
    long_run(sh, 5500)  # about 60.5 s: just past the 11th poll after parking
    check(len(out) == n0 + 1 and out[n0][0] == 0 and out[n0][1]["seq"] == seq0,
          "a parked next is answered within 55 s with the last completed fetch (%r)" % (out[n0:],))
    check(w.S["waiting"] == [], "the answered waiter is removed (%r)" % (w.S["waiting"],))


def case_ipc():
    h.case("minutely: the latest result over IPC, PEER_GONE after the worker stops")
    sh = boot_minutely(selection=("peek", "minutely"))
    run(sh, 2000)
    press(sh, A)
    run(sh, 50)
    out = z.modules(FG)["main"].OUT
    st, v = out[-1] if out else (None, None)
    check(st == 0 and isinstance(v, dict) and sorted(v.keys()) == ["body_digest", "seq", "status", "t_mono"],
          "the reply is {seq, status, t_mono, body_digest} (%r)" % (out,))
    check(v is not None and v["seq"] == 1 and v["status"] == 0 and len(v["body_digest"]) == 8
          and 0 < v["t_mono"] <= z._ticks_ms(), "one fetch done, status OK, digest and time set (%r)" % (v,))
    press(sh, B)
    run(sh, 50)
    n = len(out)
    check(sh.stop_slot(WK, z.occupant(WK)), "the worker stops")
    run(sh, 100)
    check(len(out) == n + 1 and out[-1][0] == ipc.PEER_GONE,
          "a waiting request ends with PEER_GONE after the worker stops (%r)" % (out[n:],))


def case_blank():
    h.case("screen off across a fetch: the transfer completes with the backlight at 0 until a press")
    import zeniba_power as zp

    sh = boot_minutely(ref_clock=False)
    run(sh, 1000)
    w = worker_mod()
    seq0 = w.LATEST["seq"]
    dev.HTTP["delay_ms"] = 5000
    clock = z.modules(FG)["main"].OUT
    press(sh, HOME)
    check(select(sh, "Screen off"), "Screen off listed")
    levels = []
    real = board.backlight

    def spy(level):
        levels.append(level)
        return real(level)

    board.backlight = spy
    try:
        press(sh, A)
        check(sh.mode == "blank" and board._state["backlight"] == 0, "screen off: blank screen, backlight 0")
        check(z.phase(FG) == RUNNING, "the foreground keeps running")
        presses = len(clock[2])
        long_run(sh, 70000)
        check(w.LATEST["seq"] > seq0 and w.LATEST["status"] == 0, "a fetch completed while blank (%r)" % (w.LATEST,))
        check(levels == [0] and sh.mode == "blank", "the backlight stayed at 0 until a press (%r)" % (levels,))
        press(sh, A)
        check(board._state["backlight"] == 128 and sh.mode == "app", "a press turns the backlight on at 128 and resumes the app")
        run(sh, 100)
        check(len(clock[2]) == presses, "the wake press is consumed, not delivered to the app")
        check(zp.BACKLIGHT_ON == 128 and levels == [0, 128], "the blank-screen key restores the shell's level 128 (%r)" % (levels,))
    finally:
        board.backlight = real


# A foreground that raises from a timer 2 s after start: it must crash while
# the blank screen is open (case_blank_foreground_dies).
BOOM = b"""import _zeniba as z


def boom(ctx, h):
    raise RuntimeError("crash while dark")


def start(ctx):
    z.after(2000, boom)


def on_event(ctx, kind, arg):
    pass
"""


def case_blank_foreground_dies():
    h.case("screen off: a foreground that crashes while blank restores the backlight")
    import zeniba_power as zp

    files = dict(BASE)
    files["apps/boom/main.py"] = BOOM
    volume(files, selection=("boom", None))
    sh = shell()
    run(sh, 500)
    press(sh, HOME)
    check(select(sh, "Screen off"), "Screen off listed")
    press(sh, A)
    check(sh.mode == "blank" and board._state["backlight"] == 0, "screen off with the foreground held")
    run(sh, 3000)
    check(sh.mode == "launcher", "the crash returns to the launcher")
    check(board._state["backlight"] == 128, "the backlight is back on at 128 after the blank screen was left")


def case_blank_home():
    h.case("screen off: HOME also wakes the screen and is consumed")
    import zeniba_power as zp

    sh = boot_minutely(ref_clock=False)
    run(sh, 1000)
    clock = z.modules(FG)["main"].OUT
    press(sh, HOME)
    check(select(sh, "Screen off"), "Screen off listed")
    press(sh, A)
    check(sh.mode == "blank" and board._state["backlight"] == 0, "screen off")
    presses = len(clock[2])
    press(sh, HOME)
    run(sh, 100)
    check(board._state["backlight"] == 128 and sh.mode == "app", "HOME wakes the blank screen and resumes the app (%r)" % (sh.mode,))
    check(len(clock[2]) == presses, "the HOME wake press is not delivered to the app")


def case_blank_no_wait():
    h.case("screen off: no slow-poll wait while the blank screen is open")
    sh = boot_minutely(ref_clock=False)
    run(sh, 1000)
    import zeniba_power as zp

    waits = []
    zp._sleep = lambda ms: waits.append(ms)
    press(sh, HOME)
    check(select(sh, "Screen off"), "Screen off listed")
    press(sh, A)
    check(sh.mode == "blank", "the blank screen is open")
    run(sh, 1000)
    check(waits == [], "no wait while the blank screen is open (%d)" % len(waits))


def case_sleep():
    h.case("sleep: both slots free, no transfers, link off, backlight 0, no timers; wake restarts")
    sh = boot_minutely()
    run(sh, 1000)
    fg0, wk0 = z.occupant(FG), z.occupant(WK)
    import zeniba_netapi as na
    import zeniba_power as zp

    waits = []
    zp._sleep = lambda ms: waits.append(ms)
    press(sh, HOME)
    check(select(sh, "Sleep"), "Sleep listed")
    press(sh, A)
    check(sh.mode == "sleep" and zp.STATE["asleep"], "the sleep screen is open")
    check(z.occupant(FG) == 0 and z.occupant(WK) == 0, "sleep leaves both slots free")
    check(sh.svc is None and any(e[0] == "leave" for e in dev.log), "no transfers and the link left")
    check(z.operations(FG) == 0 and z.operations(WK) == 0, "no timers left")
    check(board._state["backlight"] == 0, "backlight 0")
    n = len(dev.requests)
    long_run(sh, 120000)
    check(len(dev.requests) == n, "no request while asleep")
    check(waits and all(ms == zp.SLEEP_POLL_MS for ms in waits), "input is polled slower while asleep")
    press(sh, A)
    run(sh, 3000)
    fg1, wk1 = z.occupant(FG), z.occupant(WK)
    check(fg1 > fg0 and wk1 > wk0, "wake restarts the saved apps with higher generations (%d>%d, %d>%d)" % (fg1, fg0, wk1, wk0))
    check(sh.svc is not None and sh.net_note == "up", "the network is back (%r)" % sh.net_note)
    check(board._state["backlight"] == 128, "wake from Sleep restores the backlight at 128 (%r)" % (board._state["backlight"],))
    check(na.INJECTED and na.INJECTED[-1] == wk1 and len(dev.requests) > n,
          "the new worker gets the facade and fetches again (%r)" % (na.INJECTED,))


def case_sleep_refused():
    h.case("sleep: refused while a slot does not stop")
    sh = boot_minutely()
    run(sh, 1000)
    import zeniba_power as zp

    zp._sleep = lambda ms: None
    undo = stuck(WK)
    try:
        press(sh, HOME)
        check(select(sh, "Sleep"), "Sleep listed")
        press(sh, A)
        check(not zp.STATE["asleep"] and sh.mode != "sleep" and board._state["backlight"] != 0,
              "sleep refused while a slot does not stop")
        check(z.occupant(WK) != 0, "the stuck worker still runs")
    finally:
        undo()


def case_power_wait_awake():
    h.case("power: the slow-poll wait runs only while asleep")
    sh = boot_minutely()
    import zeniba_power as zp

    waits = []
    zp._sleep = lambda ms: waits.append(ms)
    run(sh, 1000)
    check(waits == [], "no wait while awake (%d)" % len(waits))
    press(sh, HOME)
    check(select(sh, "Sleep"), "Sleep listed")
    press(sh, A)
    run(sh, 1000)
    check(len(waits) > 0, "waits while asleep (%d)" % len(waits))
    press(sh, A)
    run(sh, 3000)
    n = len(waits)
    run(sh, 1000)
    check(len(waits) == n, "no wait after waking (%d new)" % (len(waits) - n))


def case_clock_resumed():
    h.case("clock: redraws at once on EV_RESUMED")
    sh = boot_minutely()
    run(sh, 1000)
    out = z.modules(FG)["main"].OUT
    press(sh, HOME)
    run(sh, 200)
    n = out[0]
    check(sh.resume(), "the held clock resumes")
    run(sh, 50)
    check(out[0] > n, "the clock redraws on EV_RESUMED, before its next tick (%d -> %d)" % (n, out[0]))


def case_facade_relaunch():
    h.case("netapi: a relaunched worker gets the facade again while the same service is up")
    sh = boot_minutely()
    import zeniba_netapi as na

    run(sh, 3000)
    gen0 = z.occupant(WK)
    check(gen0 != 0 and na.INJECTED == [gen0], "the first worker got the facade (%r)" % (na.INJECTED,))
    check(sh.stop_slot(WK, gen0), "the worker stops")
    sh.scan()
    pkg = sh.catalog.get("minutely")
    check(pkg is not None and sh.launch(pkg, "worker"), "the worker relaunches from the catalog")
    run(sh, 3000)
    gen1 = z.occupant(WK)
    check(gen1 > gen0 and na.INJECTED[-1] == gen1,
          "the relaunched worker generation got the facade (%r, gen %d)" % (na.INJECTED, gen1))
    check(len(worker_mod().STARTS) >= 1,
          "the relaunched worker starts a fetch after EV_NET (%r)" % (worker_mod().STARTS,))


def case_facade_no_service():
    h.case("netapi: no network service: nothing is handed over, the worker keeps running")
    files = dict(BASE)
    files.update(REF)
    volume(files, selection=("clock", "minutely"), wifi=WIFI)
    dev.requests[:] = []
    import _zeniba_net

    real_init = _zeniba_net.init

    def refuse():
        raise RuntimeError("no network service")

    _zeniba_net.init = refuse
    try:
        sh = shell()
        import zeniba_netapi as na

        check(sh.svc is None, "the service failed to start (%r)" % (sh.net_note,))
        run(sh, 3000)
        check(na.INJECTED == [], "nothing is handed over without a service (%r)" % (na.INJECTED,))
        check(z.occupant(WK) != 0, "the worker still runs without the facade (%r)" % (z.occupant(WK),))
        check(dev.requests == [], "no request without a service (%r)" % (dev.requests,))
    finally:
        _zeniba_net.init = real_init


case_attach()
case_backlight_boot_paths()
case_install()
case_offline()
case_facade()
case_offline_no_facade()
case_facade_relaunch()
case_facade_no_service()
case_rate()
case_block()
case_worker_timeout()
case_worker_no_overlap()
case_worker_http_error()
case_worker_open_fails()
case_url_default()
case_url_file()
case_url_invalid()
case_url_validation()
case_worker_waiters()
case_worker_next_before_timeout()
case_ipc()
case_blank()
case_blank_foreground_dies()
case_blank_home()
case_blank_no_wait()
case_sleep()
case_sleep_refused()
case_power_wait_awake()
case_clock_resumed()
h.finish("refapps")

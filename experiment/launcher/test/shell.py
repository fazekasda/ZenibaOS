# SPDX-License-Identifier: Apache-2.0
#
# U01 host fixture: boot, launcher and recovery through the image's own
# entry point, on the pinned unix port.
#
#   micropython -X heapsize=96M shell.py <src> <fakes> <volumes test dir>
#
# shellkit.py describes the arguments and the helpers. Prints "shell: ok".
from shellkit import (A, B, BASE, C, DOWN, EV_BUTTONS, FG, HELD, HOME, MANY, RUNNING, UP, WIFI, WK,  # noqa: F401
                      app, at, board, check, clock_seconds, dev, disk_boot, ev, h, last_shell_text, live_format,
                      press, rp2, run, select, shell, shell_frames, stuck, to_recovery, volume, worker_out, z, zdc)
import _zeniba_net  # noqa: E402
import shellkit  # noqa: E402

# What the launcher says after each recovery format (HF12).
APPS_FORMATTED = "Formatted. Copy apps over USB disk mode."
SETTINGS_FORMATTED = "Boot apps and preferences erased. Apps kept."

# ---- cases ----


def case_no_worker():
    h.case("no worker selected: the foreground starts with the slot free")
    volume(BASE, ("clock", None))
    sh = shell()
    check(ev(sh, "wk_spawn") is None, "no worker spawned")
    check(at(sh, "fg_running") is not None and sh.mode == "app", "the clock runs")
    check(z.occupant(WK) == 0, "worker slot free")
    run(sh, 3200)
    secs = clock_seconds()
    check(len(secs) >= 4, "the clock keeps drawing new times (%r)" % (secs,))
    check(z.occupant(WK) == 0 and z.occupant(FG) == ev(sh, "fg_running")[1]["gen"], "slots unchanged")
    check(at(sh, "net_off") is not None, "no Wi-Fi file: the radio stays off")
    check(not any(e[0] == "join" for e in dev.log), "no join")
    check(sh.logged.has("Wi-Fi settings absent"), "the S06 boot reader ran")
    # Live entries only: the shell clears reference 1 with an empty entry
    # once the launch is acknowledged (the seams fixture checks that).
    regs = [r for r in z._s["registrations"] if r[2]]
    check(len(regs) == 1 and regs[0][0] == 1 and regs[0][1] == "/system/apps/clock" and not regs[0][3],
          "only the foreground was registered, before run() (%r)" % (regs,))
    h.down()


def case_missing_worker():
    h.case("missing worker: the clock runs, the slot stays free and can be claimed")
    volume(BASE, ("clock", "ghost"))
    sh = shell()
    skipped = ev(sh, "wk_skipped")
    check(skipped is not None and "missing" in skipped[1]["why"], "the missing worker is reported (%r)" % (skipped,))
    check(at(sh, "fg_running") is not None, "the clock started")
    check(ev(sh, "wk_spawn") is None and z.occupant(WK) == 0, "nothing claimed the worker slot")
    run(sh, 2100)
    check(len(clock_seconds()) >= 3, "live clock (%r)" % (clock_seconds(),))
    reclaim(sh, "missing")
    h.down()


def reclaim(sh, what):
    """Home, then B on Ticker: an independent worker claims the slot."""
    press(sh, HOME)
    check(sh.mode == "launcher" and z.phase(FG) == HELD, "%s: Home opens the launcher, the clock held" % what)
    check(select(sh, "Ticker"), "%s: Ticker listed" % what)
    press(sh, B)
    gen = z.occupant(WK)
    check(gen != 0 and z.phase(WK) == RUNNING and sh.wk_gen == gen, "%s: a new worker claimed the slot (%d)" % (what, gen))
    run(sh, 500)
    out = worker_out()
    check(out is not None and out[0] >= 3, "%s: the new worker runs (%r)" % (what, out))
    check(select(sh, "clock"), "%s: clock listed" % what)
    press(sh, A)
    check(sh.mode == "app" and z.phase(FG) == RUNNING, "%s: the clock is back" % what)
    check(z.occupant(WK) == gen, "%s: the worker survived the foreground change" % what)


def case_raising_worker():
    h.case("raising worker: released before the foreground starts, the clock runs, the slot is reusable")
    volume(BASE, ("clock", "badworker"))
    sh = shell()
    spawn, stopped, launch = at(sh, "wk_spawn"), ev(sh, "wk_stopped"), ev(sh, "fg_launch")
    check(spawn is not None and stopped is not None and launch is not None, "spawn, failure and launch all happened")
    if spawn is not None and stopped is not None and launch is not None:
        check(spawn <= stopped[0] <= launch[0], "worker spawned and failed before the foreground launched (%r %r %r)"
              % (spawn, stopped[0], launch[0]))
        check(stopped[1]["reason"] == 6 and stopped[1]["detail"] >> 24 == 4, "start-failed with RuntimeError")
    check(z.occupant(WK) == 0, "the slot is free")
    check(z.operations(WK) == 0, "the failed worker's timer is gone")
    check("RuntimeError" in sh.worker_note, "the reason is kept for the launcher (%r)" % sh.worker_note)
    sh.open_launcher("")
    check("RuntimeError" in last_shell_text(), "and shown there (%r)" % last_shell_text())
    sh.mode = "app"
    run(sh, 2100)
    check(len(clock_seconds()) >= 3, "live clock (%r)" % (clock_seconds(),))
    reclaim(sh, "raising")
    h.down()


def case_independent_worker():
    h.case("independent worker: started first, kept across foreground changes and failures")
    volume(BASE, ("clock", "ticker"))
    sh = shell()
    spawn, running, launch = at(sh, "wk_spawn"), at(sh, "wk_running"), at(sh, "fg_launch")
    check(None not in (spawn, running, launch) and spawn <= running <= launch,
          "worker spawned and running before the foreground launched (%r %r %r)" % (spawn, running, launch))
    first = [l for l in z._s["launches"]]
    check(len(first) == 2 and first[0][0] == WK and first[1][0] == FG, "launch order: worker, then foreground")
    wk = z.occupant(WK)
    run(sh, 1000)
    n0 = worker_out()[0]
    press(sh, HOME)
    check(sh.mode == "launcher" and z.phase(FG) == HELD, "Home holds the clock and opens the launcher")
    check("Home" in last_shell_text(), "the launcher says why it opened")
    clock = z.occupant(FG)
    check(select(sh, "crasher"), "crasher listed")
    press(sh, A)
    replaced = [n for n in sh.notices if n[0] == 2 and n[1] == FG and n[2] == clock]
    check(replaced and replaced[0][3] == 4, "the clock was replaced")
    run(sh, 700)
    stopped = ev(sh, "fg_stopped")
    check(stopped is not None and stopped[1]["reason"] == 7, "crasher raised after it started")
    check(sh.mode == "launcher", "back in the launcher")
    text = last_shell_text()
    check("crasher raised: ValueError at line 6" in text, "the reason is on screen (%r)" % text)
    check(z.occupant(WK) == wk and z.phase(WK) == RUNNING, "the independent worker is the same instance")
    run(sh, 500)
    check(worker_out()[0] > n0, "and keeps running")
    check(select(sh, "exiter"), "exiter listed")
    press(sh, A)
    press(sh, A)
    check(sh.mode == "launcher" and "exiter exited" in last_shell_text(), "an exiting app returns to the launcher")
    check(z.occupant(WK) == wk, "the worker is still the same instance")
    h.down()


def case_missing_foreground():
    h.case("missing foreground: the launcher opens with the reason and works")
    volume(BASE, ("ghost", None))
    sh = shell()
    check(sh.mode == "launcher" and ev(sh, "fg_launch") is None, "nothing launched; the launcher is shown")
    text = last_shell_text()
    check("ghost" in text and "missing" in text, "the reason is on screen (%r)" % text)
    check(select(sh, "clock"), "clock listed")
    press(sh, A)
    check(sh.mode == "app" and z.phase(FG) == RUNNING, "the clock launches from the launcher")
    run(sh, 2100)
    check(len(clock_seconds()) >= 3, "live clock")
    h.down()


def case_raising_foreground():
    h.case("raising foreground: start() raises, the launcher shows why")
    volume(BASE, ("raiser", "ticker"))
    sh = shell()
    stopped = ev(sh, "fg_stopped")
    check(stopped is not None and stopped[1]["reason"] == 6, "start-failed")
    text = last_shell_text()
    check(sh.mode == "launcher" and "raiser failed to start: ValueError at line 5" in text,
          "the reason is on screen (%r)" % text)
    check(z.occupant(FG) == 0, "the foreground slot is free")
    check(z.phase(WK) == RUNNING, "the worker started before it keeps running")
    check(select(sh, "clock"), "clock listed")
    press(sh, A)
    check(sh.mode == "app" and z.phase(FG) == RUNNING, "the clock launches")
    h.down()


def case_no_selection():
    h.case("no saved selection: the launcher")
    volume(BASE)
    sh = shell()
    check(sh.mode == "launcher" and "No default app" in last_shell_text(), "launcher with the reason")
    check(z._s["inits"] == 0, "no app runtime needed yet")
    check(select(sh, "clock"), "clock listed")
    press(sh, A)
    check(sh.mode == "app" and z.phase(FG) == RUNNING, "launches")
    h.down()


def case_listing():
    h.case("listing: roles, compatibility, reasons; launches beyond eight packages")
    volume(BASE, ("clock", "ticker"), many=MANY)
    sh = shell()
    wk = z.occupant(WK)
    press(sh, HOME)
    import zeniba_icons
    reads = []
    original = zeniba_icons.package
    def counted(pkg):
        reads.append(pkg.name)
        return original(pkg)
    zeniba_icons.package = counted
    try:
        press(sh, C)
        check(len(reads) == 6, "rescan loads only the visible page")
        press(sh, DOWN)
        sh.draw_launcher()
        check(len(reads) == 6, "selection and redraw reuse the visible icons")
        for _ in range(5):
            press(sh, DOWN)
        check(len(reads) == 12, "next page loads its own six icons")
    finally:
        zeniba_icons.package = original
    tags = dict((i.label, sh.tag(i.pkg)) for i in sh.items if i.pkg is not None)
    check(tags.get("clock") == "FG" and tags.get("Ticker") == "WK" and tags.get("Combo") == "FG+WK",
          "roles: %r" % ([(k, tags.get(k)) for k in ("clock", "Ticker", "Combo")],))
    check(tags.get("eink") == "!" and tags.get("badjson") == "!", "incompatible and invalid packages marked")
    packages = len(set(k.split("/")[1] for k in BASE))
    check(len(sh.items) == packages + MANY + 2, "every package and the two system rows listed (%d)" % len(sh.items))
    check(select(sh, "eink"), "eink listed")
    text = last_shell_text()
    check("incompatible" in text and "296x128" in text, "the mismatch is explained (%r)" % text)
    launches = len(z._s["launches"])
    press(sh, A)
    check(len(z._s["launches"]) == launches and sh.mode == "launcher", "eink is not launched")
    check("296x128" in sh.message or "display" in sh.message, "the refusal is shown (%r)" % sh.message)
    check(select(sh, "badjson"), "badjson listed")
    check("invalid" in last_shell_text(), "invalid manifest explained")
    ok = 0
    for i in range(MANY):
        if not select(sh, "app%02d" % i):
            continue
        press(sh, A)
        frames = [f for f in board._state["frames"] if isinstance(f[1], tuple) and f[1][0] == FG]
        if sh.mode == "app" and frames and "APP %02d" % i in frames[-1][2]:
            ok += 1
        press(sh, HOME)
    check(ok == MANY, "all %d extra packages launched from the launcher (%d)" % (MANY, ok))
    after_run = [r for r in z._s["registrations"] if r[3] and r[2]]
    roots = set(r[1] for r in after_run)
    check(len(roots) >= MANY and len(set(r[1] for r in z._s["registrations"])) > 8,
          "%d distinct packages registered after run()" % len(roots))
    check(z.occupant(WK) == wk, "the boot worker kept running throughout")
    check(len(sh.notices) <= 32 and len(sh.events) <= 128, "the shell keeps bounded history (%d notices, %d events)"
          % (len(sh.notices), len(sh.events)))
    check(select(sh, "Combo"), "Combo listed")
    press(sh, B)
    check(sh.message.startswith("Worker slot busy"), "a second worker is refused while one runs (%r)" % sh.message)
    h.down()


class _Erased:
    pass


def case_recovery_disk():
    h.case("corrupt public volume: recovery, then USB disk mode from recovery")
    volume(BASE, ("clock", "ticker"))
    rp2.FLASH[h.PUBLIC[0]:h.PUBLIC[0] + 4096] = b"\xff" * 4096
    sh = shell()
    check(sh.mode == "recovery", "recovery on screen")
    text = last_shell_text()
    check("RECOVERY" in text and "corrupt" in text, "the state is on screen (%r)" % text)
    check(z._s["inits"] == 0 and not z._s["launches"], "no app started")
    check(not dev.log, "no radio")
    labels = [i[0] for i in sh.recovery_items]
    check(labels[:3] == ["Retry the app volume", "USB disk mode", "Format the app volume"], "items %r" % labels)
    w0 = h.writes()
    press(sh, DOWN)
    press(sh, DOWN)
    press(sh, A)
    check(sh.mode == "confirm", "format asks first")
    press(sh, B)
    check(sh.mode == "confirm" and h.writes() == w0, "one B press: still asking, nothing written")
    press(sh, A)
    check(sh.mode == "recovery" and h.writes() == w0, "one B then another button cancels; nothing written")
    press(sh, DOWN)
    try:
        press(sh, A)
        check(False, "disk mode did not reset")
    except SystemExit:
        pass
    log = zdc._sim_log()
    check(log[3] == 1, "one disk-mode reset requested (%r)" % (log,))
    import zeniba_volumes as zv

    check(zv.public_state()[0] == zv.RELEASED, "the public volume was released first")
    h.down()
    h.case("disk-mode boot after the request")
    # The flash stays as the request left it; only the boot kind changes.
    sh = disk_boot()
    check(sh is not None and sh.mode == "disk", "disk screen")
    check("USB DISK MODE" in last_shell_text(), "drawn")
    check(zdc.state() == zdc.EXPORTED, "the public volume is exported")
    check(z._s["inits"] == 0 and board._state["inits"] == 1, "no runtime, display only")
    h.down()


def case_launcher_disk():
    h.case("USB disk mode from the launcher: both slots stopped first")
    volume(BASE, ("clock", "ticker"))
    sh = shell()
    check(z.occupant(FG) and z.occupant(WK), "both slots occupied")
    press(sh, HOME)
    check(select(sh, "USB disk mode"), "listed")
    try:
        press(sh, A)
        check(False, "disk mode did not reset")
    except SystemExit:
        pass
    stopped = ev(sh, "stopped_all")
    check(stopped is not None and stopped[1]["fg"] == 0 and stopped[1]["wk"] == 0, "both slots free before the reset")
    check(zdc._sim_log()[3] == 1, "one disk-mode reset")
    h.down()


def case_gesture():
    h.case("recovery gesture: C held at start skips the saved apps")
    volume(BASE, ("clock", "ticker"))
    sh = shell(held=board.C)
    check(sh.mode == "recovery" and "C was held" in last_shell_text(), "recovery with the reason")
    check(z._s["inits"] == 0 and not z._s["launches"] and not dev.log, "nothing started, no radio")
    labels = [i[0] for i in sh.recovery_items]
    check("Open the launcher" in labels and "USB disk mode" in labels, "recovery offers %r" % labels)
    for _ in range(labels.index("Open the launcher")):
        press(sh, DOWN)
    press(sh, A)
    check(sh.mode == "launcher", "the launcher opens")
    check(select(sh, "clock"), "clock listed")
    press(sh, A)
    check(sh.mode == "app" and z.phase(FG) == RUNNING and z.occupant(WK) == 0, "the clock runs; no saved worker")
    h.down()


def case_network():
    h.case("Wi-Fi: the join starts after the foreground; delayed association")
    volume(BASE, ("clock", "ticker"), wifi=WIFI)
    dev.RADIO["up_after"] = 2000
    sh = shell()
    fg = at(sh, "fg_running")
    port = [e[1] for e in dev.log if e[0] == "port"]
    join = [e[1] for e in dev.log if e[0] == "join"]
    check(fg is not None and port and join and port[0] >= fg and join[0] >= fg,
          "service created and join started after the foreground ran (fg %r port %r join %r)" % (fg, port, join))
    check(_zeniba_net._inits[0] == 1, "the network stack initialised once")
    check(at(sh, "net_joining") is not None and sh.net_note == "joining", "joining")
    check(sh.logged.lines.index([s for s in sh.logged.lines if "boot selection" in s][0]) <
          sh.logged.lines.index([s for s in sh.logged.lines if "foreground clock launched" in s][0]),
          "selection read before launch")
    run(sh, 1900)
    check(sh.net_note == "joining" and len(clock_seconds(since=join[0] + 1)) >= 1,
          "the clock ticks while joining (%r %r)" % (sh.net_note, clock_seconds(since=join[0])))
    run(sh, 1000)
    up = ev(sh, "link")
    check(up is not None and up[1]["state"] == "up" and up[0] - join[0] >= 2000, "the link comes up (%r)" % (up,))
    check(z.phase(FG) == RUNNING and z.phase(WK) == RUNNING, "apps unaffected")
    h.down()
    h.case("Wi-Fi: offline, the network never answers")
    volume(BASE, ("clock", None), wifi=WIFI)
    dev.RADIO["up_after"] = None
    sh = shell()
    run(sh, 31000)
    st = [e[2]["state"] for e in sh.events if e[0] == "link"]
    check(st == ["failed"], "the join fails at its deadline (%r)" % (st,))
    secs = clock_seconds()
    check(len(secs) >= 30, "the clock kept ticking for 31 s offline (%d)" % len(secs))
    check(sh.mode == "app" and z.phase(FG) == RUNNING, "still running")
    dev.RADIO["up_after"] = 0
    h.down()
    h.case("Wi-Fi: a boot offline joins once the network answers, without the wearer")
    volume(BASE, ("clock", None), wifi=WIFI)
    dev.RADIO["up_after"] = None
    sh = shell()
    run(sh, 31000)
    failed = ev(sh, "link")
    check(failed is not None and failed[1]["state"] == "failed", "the first join fails at its deadline (%r)" % (failed,))
    dev.RADIO["up_after"] = 0  # the access point is back
    run(sh, 6000)
    st = [e[2]["state"] for e in sh.events if e[0] == "link"]
    joins = [e[1] for e in dev.log if e[0] == "join"]
    check(st[-1:] == ["up"] and len(joins) == 2 and joins[1] - failed[0] >= 5000,
          "an automatic retry 5 s after the failure brings the link up (%r joins %r failed at %r)"
          % (st, joins, failed and failed[0]))
    check(sh.mode == "app" and z.phase(FG) == RUNNING, "still running after the retry")
    dev.RADIO["up_after"] = 0
    h.down()


def case_format():
    h.case("recovery format: three B presses format the public volume; private settings kept")
    volume(BASE, ("clock", None))
    rp2.FLASH[h.PUBLIC[0]:h.PUBLIC[0] + 4096] = b"\x00" * 4096
    priv = h.digest(h.PRIVATE)
    sh = shell()
    check(sh.mode == "recovery", "recovery")
    labels = [i[0] for i in sh.recovery_items]
    for _ in range(labels.index("Format the app volume")):
        press(sh, DOWN)
    press(sh, A)
    w0 = h.writes()
    press(sh, B)
    check(h.writes() == w0 and sh.mode == "confirm", "nothing written after one press")
    press(sh, B)
    check(h.writes() == w0 and sh.mode == "confirm", "nothing written after two presses")
    press(sh, B)
    check(sh.mode == "launcher", "formatted, launcher shown")
    check(sh.reason == APPS_FORMATTED and APPS_FORMATTED in last_shell_text(),
          "the app volume format asks for the apps to be copied back (%r)" % (sh.reason,))
    import zeniba_volumes as zv

    check(zv.public_available(), "the public volume mounts")
    check(h.digest(h.PRIVATE) == priv, "private partition byte-identical")
    h.down()


def case_live_format():
    h.case("format from the launcher: both slots and the network stopped before the first write")
    volume(BASE, ("clock", "ticker"), wifi=WIFI)
    sh = shell()
    check(z.phase(FG) == RUNNING and z.phase(WK) == RUNNING and sh.svc is not None,
          "the clock, a worker and the network run")
    seen, _w0 = live_format(sh)
    check(seen is not None and seen["fg"] == 0 and seen["wk"] == 0 and seen["writes"] == 0 and seen["leave"]
          and not seen["svc"], "both slots free and the network stopped before the first format write (%r)" % (seen,))
    import zeniba_volumes as zv

    check(sh.mode == "launcher" and zv.public_available(), "formatted, the launcher shown")
    check(z.occupant(FG) == 0 and z.occupant(WK) == 0 and sh.net_note == "off", "nothing restarted on the new volume")
    h.down()
    h.case("format from the launcher: refused while a slot does not stop")
    volume(BASE, ("clock", "ticker"), wifi=WIFI)
    sh = shell()
    import zeniba_volumes as zv

    wk = z.occupant(WK)
    pub = h.digest(h.PUBLIC)
    undo = stuck(WK)
    try:
        seen, w0 = live_format(sh)
    finally:
        undo()
    check(seen is None and h.writes() == w0 and h.digest(h.PUBLIC) == pub,
          "format refused with a slot occupied; the volume untouched")
    check(zv.public_available(), "format refused: the volume stays mounted")
    text = last_shell_text()
    check(sh.mode == "recovery" and "nothing was erased" in text, "the refusal is on screen (%r)" % text)
    check(z.occupant(WK) == wk and z.phase(WK) == RUNNING and sh.svc is not None,
          "the worker that did not stop and the network are left running")
    h.down()


def case_disk_refused():
    h.case("USB disk mode from the launcher: refused while a slot does not stop")
    volume(BASE, ("clock", "ticker"))
    sh = shell()
    wk = z.occupant(WK)
    press(sh, HOME)
    check(select(sh, "USB disk mode"), "listed")
    undo = stuck(WK)
    reset = False
    try:
        press(sh, A)
    except SystemExit:
        reset = True
    finally:
        undo()
    import zeniba_volumes as zv

    check(not reset and zdc._sim_log()[3] == 0 and zv.public_available(),
          "disk mode refused with a slot occupied: no reset, the volume still mounted")
    text = last_shell_text()
    check("did not stop" in text, "the disk-mode refusal is on screen (%r)" % text)
    check(z.occupant(WK) == wk and z.phase(WK) == RUNNING, "the worker that did not stop keeps running")
    h.down()


def case_recovery_disk_network():
    h.case("USB disk mode from recovery without a runtime: the network is shut down first")
    volume(BASE, wifi=WIFI)
    sh = shell()
    check(sh.mode == "launcher" and not sh.runtime and sh.svc is not None,
          "no saved apps: the launcher, no runtime, the network started")
    to_recovery(sh, "USB disk mode")
    try:
        press(sh, A)
        check(False, "disk mode did not reset")
    except SystemExit:
        pass
    stopped = ev(sh, "stopped_all")
    check(stopped is not None and stopped[1]["net"] and any(e[0] == "leave" for e in dev.log),
          "the network is shut down before the disk-mode reset")
    check(zdc._sim_log()[3] == 1, "one disk-mode reset")
    h.down()


def case_clock():
    h.case("clock: the boot log reports what board.init() did with the always-on timer")
    volume(BASE, ("clock", None))
    sh = shell()
    check(sh.logged.has("clock kept"), "a timer at the chip time is kept (%r)" % (sh.logged.lines,))
    h.down()
    h.case("clock: a timer at 2021 with a valid chip copies the PCF85063A time")
    sh = shell(aon=(2021, 1, 1, 0, 0, 0))
    check(sh.logged.has("clock copied-from-pcf85063a"), "the copy is logged (%r)" % (sh.logged.lines,))
    check(board._aon_year() == 2026, "the timer now reads the chip's year (%d)" % (board._aon_year(),))
    h.down()
    h.case("clock: a timer at 2021 with an unset chip stays unset")
    sh = shell(aon=(2021, 1, 1, 0, 0, 0), rtc_status=1)
    check(sh.logged.has("clock unset"), "the refusal is logged (%r)" % (sh.logged.lines,))
    check(board._aon_year() == 2021, "the timer is left at 2021 (%d)" % (board._aon_year(),))
    h.down()


def case_registration():
    h.case("registration after run(): refused while a launch is pending, then accepted")
    volume(BASE, ("clock", None))
    sh = shell()
    check(z._s["frozen"], "run() has started")
    z.register_package(2, "/system/apps/ticker", "worker.py")
    check(z._s["registrations"][-1][3], "registered after run() with nothing pending")
    gen = z.spawn_worker(2)
    check(gen > 0 and z.phase(WK) == 1, "a worker launch is pending (Starting)")
    try:
        z.register_package(1, "/system/apps/crasher", "main.py")
        check(False, "registered during a pending launch")
    except OSError as e:
        check(e.args[0] == 16, "EBUSY while the supervisor reports a pending launch")
    check(sh.register(1, "/system/apps/raiser", "main.py") is None, "the shell waits the launch out and registers")
    check(z.phase(WK) == RUNNING and z._s["registry"][0] == ("/system/apps/raiser", "main.py"), "registered")
    check(z.phase(FG) == RUNNING and z.occupant(FG) == ev(sh, "fg_running")[1]["gen"],
          "the running clock keeps the package it was launched with")
    run(sh, 1100)
    check(len(clock_seconds()) >= 2, "and keeps drawing")
    h.down()


def case_names():
    h.case("non-ASCII names: one placeholder cell per character, ASCII drawn as it is")
    files = dict(BASE)
    files[b"apps/caf\x82/main.py"] = app(96)  # "café" as a host writes it in code page 437
    h.make_vendor_fat(files, shellkit.dirs_of(BASE) + [b"apps/caf\x82"])
    sh = shell()
    check(sh.mode == "launcher", "no saved apps: the launcher")
    check(select(sh, "caf\u00e9"), "the code page 437 folder is listed as caf\u00e9")
    drawn = shell_frames()[-1]
    check(">caf?" in drawn, "caf\u00e9 is drawn as caf?, one cell per character (%r)" % (drawn,))
    bad = [s for s in drawn if [c for c in s if not " " <= c <= "~"]]
    check(not bad, "every string drawn is printable ASCII, one cell per character (%r)" % (bad,))
    check("ZenibaOS" in drawn, "an ASCII string is drawn unchanged")
    import zeniba_shell

    pr = getattr(zeniba_shell, "printable", None)
    s = "Storage and recovery"
    check(pr is not None and pr(s) is s, "an ASCII string passes through without a copy")
    check(pr is not None and pr("a\u00e9\u20ac\n~") == "a???~", "each character outside 0x20-0x7E becomes one ?")
    h.down()


def _rm_package(name):
    import os

    d = "/system/apps/" + name
    for f in os.listdir(d):
        os.remove(d + "/" + f)
    os.rmdir(d)


def case_selection():
    h.case("rescan: the selected row is kept by identity, not by index")
    volume(BASE)
    sh = shell()
    check(sh.mode == "launcher", "no saved apps: the launcher")
    labels = [i.label for i in sh.items]
    check(labels.index("crasher") < labels.index("clock"), "crasher is listed before clock (%r)" % (labels,))
    check(select(sh, "clock"), "clock listed")
    _rm_package("crasher")
    press(sh, C)
    check(sh.items[sh.sel].label == "clock",
          "a package listed earlier removed: the rescan keeps clock selected (%r)" % (sh.items[sh.sel].label,))
    import os

    os.mkdir("/system/apps/aaa")
    with open("/system/apps/aaa/main.py", "wb") as f:
        f.write(app(95))
    press(sh, C)
    labels = [i.label for i in sh.items]
    check("aaa" in labels and sh.items[sh.sel].label == "clock",
          "a package added: the rescan keeps clock selected (%r, %r)" % (labels, sh.items[sh.sel].label))
    check(select(sh, "USB disk mode"), "USB disk mode listed")
    _rm_package("badjson")
    press(sh, C)
    check(sh.items[sh.sel].label == "USB disk mode",
          "a package removed: the rescan keeps the USB disk mode row selected (%r)" % (sh.items[sh.sel].label,))
    check(select(sh, "exiter"), "exiter listed")
    i = sh.sel
    _rm_package("exiter")
    press(sh, C)
    check(sh.sel == i and "exiter" not in [it.label for it in sh.items],
          "the selected package removed: the rescan keeps the index (%d, %d)" % (sh.sel, i))
    check(select(sh, "clock"), "clock listed")
    press(sh, A)
    check(sh.mode == "app", "the clock runs")
    press(sh, HOME)
    check(sh.mode == "launcher" and sh.items[sh.sel].label == "clock", "Home: the launcher keeps the clock row selected")
    to_recovery(sh, "Open the launcher")
    press(sh, A)
    check(sh.mode == "launcher" and sh.items[sh.sel].label == "Storage and recovery",
          "back from recovery: the launcher selects the row it was left on (%r)" % (sh.items[sh.sel].label,))
    h.down()


def case_format_settings():
    h.case("recovery format of the settings volume: its own message, the apps kept")
    volume(BASE)
    # Both littlefs superblocks zeroed: the boot leaves the volume unmounted.
    rp2.FLASH[h.PRIVATE[0]:h.PRIVATE[0] + 8192] = b"\x00" * 8192
    sh = shell()
    check(sh.mode == "launcher", "no saved apps: the launcher")
    pub = h.digest(h.PUBLIC)
    to_recovery(sh, "Format settings volume")
    press(sh, A)
    check(sh.mode == "confirm", "format asks first")
    text = last_shell_text()
    check("boot apps" in text and "device preferences" in text and ".." not in text,
          "the confirmation names the boot apps and the device preferences in full (%r)" % (text,))
    for _ in range(3):
        press(sh, B)
    import zeniba_storage as zs

    check(zs.private_state()[0] == zs.FORMATTED, "the settings volume is formatted (%r)" % (zs.private_state(),))
    check(h.digest(h.PUBLIC) == pub, "public partition byte-identical")
    text = last_shell_text()
    check(sh.mode == "launcher" and sh.reason == SETTINGS_FORMATTED and SETTINGS_FORMATTED in text,
          "the settings format says what was erased and that the apps are kept (%r)" % (text,))
    h.down()


case_registration()
case_no_worker()
case_missing_worker()
case_raising_worker()
case_independent_worker()
case_missing_foreground()
case_raising_foreground()
case_no_selection()
case_listing()
case_recovery_disk()
case_launcher_disk()
case_gesture()
case_network()
case_format()
case_live_format()
case_disk_refused()
case_recovery_disk_network()
case_clock()
case_names()
case_selection()
case_format_settings()
h.finish("shell")

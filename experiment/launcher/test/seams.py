# SPDX-License-Identifier: Apache-2.0
#
# U01 seam fixture: the extension API that U02-U04 build on (docs/launcher.md,
# "For later tasks"), on the pinned unix port.
#
#   micropython -X heapsize=96M seams.py <src> <fakes> <volumes test dir>
#
# shellkit.py describes the arguments and the helpers. Extensions are
# objects with an attach() put into sys.modules under the names in
# zeniba_shell.EXTENSIONS, so the shell imports them as it would the frozen
# modules. Also checks the stand-ins later fixtures rely on: owner(),
# queued() and resume() of _zeniba, the zeniba_ipc stand-in and
# _zeniba_board.rtc_set(). Prints "seams: ok".
import sys

from shellkit import (A, B, BASE, DOWN, FG, HELD, HOME, RUNNING, UP, WIFI, WK, at, board, check, clock_seconds,  # noqa: F401
                      dev, ev, h, last_shell_text, live_format, press, rp2, run, select, shell, stuck, volume, z,
                      zdc)

STARTED, STOPPED = 1, 2
REQUESTED, OWNER_STOPPED, START_FAILED = 1, 3, 6
OWNED_REF = 3
VALUE_ERROR = 6
EV_RESUMED = 0x4202

# A spawns OWNED_REF, B and UP the shell's references 2 and 1. OUT[1]
# records the EV_RESUMED events.
OWNER = b"""import _zeniba as z
import _zeniba_board as b
OUT = [[], []]


def start(ctx):
    b.fill(0, 0, b.WIDTH, b.HEIGHT, 0)
    b.text(4, 50, "OWNER", 2, 0xFFFF)
    b.present()


def on_event(ctx, kind, arg):
    if kind == 0x4201 and arg & 0x10:
        OUT[0].append(z.spawn_worker(3))
    if kind == 0x4201 and arg & 0x08:
        OUT[0].append(z.spawn_worker(2))
    if kind == 0x4201 and arg & 0x02:
        OUT[0].append(z.spawn_worker(1))
    if kind == 0x4202:
        OUT[1].append(arg)
"""

# A foreground without a worker. Once event 0x4300 arms it, it tries
# OWNED_REF every millisecond until a spawn is accepted, and records each
# result.
GRABBER = b"""import _zeniba as z
OUT = []


def tick(ctx, h):
    if not OUT or OUT[-1] <= 0:
        OUT.append(z.spawn_worker(3))


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    if kind == 0x4300:
        z.after(1, tick, 1)
"""

TICKER = b"""import _zeniba as z
OUT = [0, None]


def tick(ctx, h):
    OUT[0] += 1


def start(ctx):
    OUT[1] = ctx[1]
    z.after(100, tick, 100)


def on_event(ctx, kind, arg):
    pass
"""

DASH = b"""import zeniba_ipc as ipc
import _zeniba_board as b
OUT = {"got": [], "sent": [], "err": []}


def cb(ctx, rid, status, value):
    OUT["got"].append((rid, status, repr(value)))
    if type(value) is dict:
        value["t"].append(9)


def start(ctx):
    b.fill(0, 0, b.WIDTH, b.HEIGHT, 0)
    b.text(4, 50, "DASH", 2, 0xFFFF)
    b.present()


def on_event(ctx, kind, arg):
    if kind != 0x4201:
        return
    if arg & 0x10:
        OUT["sent"].append(ipc.request("weather", "latest", cb, 1000))
    if arg & 0x08:
        for _ in range(5):
            OUT["sent"].append(ipc.request("weather", "slow", cb, 60000))
    if arg & 0x02:
        OUT["sent"].append(ipc.request("weather", "slow", cb, 300))
    if arg & 0x01:
        try:
            ipc.request("weather", "x" * 600, cb)
        except ValueError:
            OUT["err"].append("ValueError")
"""

WEATHER = b"""import zeniba_ipc as ipc
OUT = {"n": 0, "held": [], "latest": {"t": [1, 2]}}


def on_request(ctx, rid, value):
    if value == "latest":
        OUT["n"] += 1
        ipc.reply(rid, OUT["latest"])
    else:
        OUT["held"].append(rid)


def start(ctx):
    ipc.register("weather", on_request)


def on_event(ctx, kind, arg):
    pass
"""

SEAMS = dict(BASE)
SEAMS.update({
    "apps/owner/app.json": b'{"name": "Owner", "foreground": "main.py", "worker": "bg.py"}',
    "apps/owner/main.py": OWNER,
    "apps/owner/bg.py": TICKER,
    "apps/loner/main.py": OWNER,
    "apps/grabber/main.py": GRABBER,
    "apps/dash/main.py": DASH,
    "apps/weather/app.json": b'{"worker": "w.py"}',
    "apps/weather/w.py": WEATHER,
})
EXT_NAMES = ("zeniba_procman", "zeniba_prefs", "zeniba_files", "zeniba_netapi", "zeniba_power")


class Ext:
    """A stand-in for a frozen extension module."""

    def __init__(self, attach):
        self.attach = attach


def install(**exts):
    for name in EXT_NAMES:
        sys.modules.pop(name, None)
    for name, attach in exts.items():
        sys.modules[name] = Ext(attach)


ST = {}


def reset_state():
    ST.clear()
    ST.update(draws=0, keys=[], homes=[], claim=False, notices=0, raise_notice=False, started=[], before=[],
              steps=0, files_step=0, prefs_runs=0)


class ProcScreen:
    def draw(self, sh):
        ST["draws"] += 1
        sh.clear()
        sh.text(2, 1, "PROCS")
        sh.present()

    def key(self, sh, keys):
        ST["keys"].append(keys)
        if keys & HOME:
            sh.open_launcher("")


def procman(sh):
    def home(gen):
        ST["homes"].append(gen)
        if ST["claim"]:
            sh.open_screen("procs")
            return True
        return False

    def notice(n):
        ST["notices"] += 1
        if ST["raise_notice"]:
            raise RuntimeError("notice hook fails")

    def started(slot, gen, proc):
        ST["started"].append((slot, gen, proc.pkg_id if proc is not None else None))

    def before(role, pkg):
        ST["before"].append((role, pkg.id, sh.busy()))

    def step():
        ST["steps"] += 1

    sh.add_row(150, "Procs", lambda s, k: s.open_screen("procs"), "Processes")
    sh.add_screen("procs", ProcScreen())
    sh.on("home", home)
    sh.on("notice", notice)
    sh.on("started", started)
    sh.on("before_launch", before)
    sh.on("step", step)


def prefs(sh):
    def action(s, keys):
        ST["prefs_runs"] += 1
        raise ValueError("prefs row fails")

    sh.add_row(120, "Prefs", action, lambda s: "detail from prefs")


def files(sh):
    sh.add_row(250, "Files", lambda s, k: None, "Files")
    sh.add_screen("files", ProcScreen())

    def step():
        ST["files_step"] += 1

    sh.on("step", step)
    raise ValueError("files attach fails")


def rows(sh):
    return [i.label for i in sh.items if i.pkg is None]


def occupants():
    return z.occupant(FG), z.occupant(WK)


def stops(sh, slot, gen):
    return [n for n in sh.notices if n[0] == STOPPED and n[1] == slot and n[2] == gen]


# ---- cases ----


def case_extensions():
    h.case("extensions: discovery, failure isolation, row order, screens and hooks")
    reset_state()
    install(zeniba_procman=procman, zeniba_prefs=prefs, zeniba_files=files)
    volume(SEAMS, ("clock", None))
    sh = shell()
    check(sh.extensions == ["zeniba_procman", "zeniba_prefs"], "the two good extensions attached (%r)" % sh.extensions)
    check(sh.logged.has("zeniba_files attach() raised"), "the raising attach() is logged")
    check(not any("zeniba_netapi" in s or "zeniba_power" in s for s in sh.logged.lines),
          "absent extensions are skipped quietly")
    check(sh.mode == "app" and z.phase(FG) == RUNNING, "the boot went on: the clock runs")
    check("files" not in sh.screens and not any(r[2] == "Files" for r in sh.rows),
          "nothing of the failed extension stays registered")
    run(sh, 1100)
    check(ST["files_step"] == 0 and ST["steps"] > 100, "only the attached extension's step hook runs (%d %d)"
          % (ST["files_step"], ST["steps"]))
    check(ST["started"] and ST["started"][0][0] == FG and ST["started"][0][2] == "clock",
          "the started hook names the boot foreground (%r)" % (ST["started"],))
    check(ST["before"] and ST["before"][0][:2] == ("foreground", "clock") and ST["before"][0][2],
          "before_launch ran for the boot launch, with busy() true (%r)" % (ST["before"],))
    try:
        sh.on("home", lambda gen: True)
        check(False, "a second home hook was accepted")
    except ValueError:
        check(True, "exactly one hook may claim home")
    # Unclaimed Home: U01's hold and launcher.
    fg = z.occupant(FG)
    press(sh, HOME)
    check(sh.mode == "launcher" and "Home" in last_shell_text() and z.phase(FG) == HELD and ST["homes"] == [fg],
          "an unclaimed Home holds the foreground and opens the launcher")
    check(sh.procs[FG] is not None and sh.procs[FG].held, "Proc.held is set")
    check(rows(sh) == ["Prefs", "Procs", "USB disk mode", "Storage and recovery"],
          "menu order follows order, not attach order (%r)" % rows(sh))
    check(select(sh, "Prefs") and "detail from prefs" in last_shell_text(), "a row's detail(shell) is shown")
    press(sh, A)
    check(ST["prefs_runs"] == 1 and sh.mode == "launcher" and sh.message == "Prefs failed",
          "a raising row action is contained (%r)" % sh.message)
    check(select(sh, "Procs"), "Procs listed")
    press(sh, A)
    check(sh.mode == "procs" and ST["draws"] >= 1 and "PROCS" in last_shell_text(), "the row opens its screen")
    press(sh, UP)
    press(sh, HOME)
    check(ST["keys"] == [UP, HOME] and sh.mode == "launcher", "a screen gets its keys, HOME included (%r)"
          % (ST["keys"],))
    check(sh.resume() and sh.mode == "app" and z.phase(FG) == RUNNING and not sh.procs[FG].held,
          "resume() gives the held clock the display back")
    n0 = len(clock_seconds())
    run(sh, 1100)
    check(len(clock_seconds()) > n0, "and it draws again")
    # Claimed Home: the hook's screen, no launcher.
    ST["claim"] = True
    launchers = len([e for e in sh.events if e[0] == "launcher"])
    press(sh, HOME)
    check(sh.mode == "procs" and z.phase(FG) == HELD and ST["keys"] == [UP, HOME],
          "a claimed Home opens the hook's screen; the press is not replayed to it")
    check(len([e for e in sh.events if e[0] == "launcher"]) == launchers, "and no launcher")
    # A raising hook is contained: the shell still applies the notice.
    ST["raise_notice"] = True
    sh.resume()
    import zeniba_packages as zp

    check(sh.launch(zp.find("ticker"), "worker"), "a worker starts while the notice hook raises")
    t0 = z._ticks_ms()
    run(sh, 1100)
    check(sh.logged.has("notice hook of zeniba_procman raised") and sh.procs[WK] is not None
          and sh.procs[WK].pkg_id == "ticker" and z.phase(FG) == RUNNING and clock_seconds(since=t0),
          "a raising notice hook is logged, the notice applied and the clock keeps running")
    install()
    h.down()
    for what in ("gesture", "unusable volume"):
        h.case("extensions: a %s recovery runs no extension code" % what)
        reset_state()
        called = []

        def raising(sh):
            called.append("raising")
            raise ValueError("attach fails")

        def hanging(sh):
            # Stands in for an attach() that would never return: it only
            # records the call, so a run that reaches it fails the check
            # below instead of hanging the fixture.
            called.append("hanging")

        install(zeniba_procman=hanging, zeniba_files=raising)
        if what == "gesture":
            volume(SEAMS, ("clock", "ticker"))
            sh = shell(held=board.C)
            shown = "C was held" in last_shell_text()
        else:
            volume(SEAMS, ("clock", "ticker"))
            rp2.FLASH[h.PUBLIC[0]:h.PUBLIC[0] + 4096] = b"\xff" * 4096
            sh = shell()
            shown = "cannot be used" in last_shell_text()
        check(sh.mode == "recovery" and shown and not sh.extensions,
              "the %s still opens recovery (%r)" % (what, last_shell_text()))
        check(called == [], "no extension code runs on a %s recovery boot (%r)" % (what, called))
        check(rows(sh) == [] and sh.screens == {} and all(not v for v in sh.hooks.values()),
              "nothing of an extension is registered (%r)" % (sh.rows,))
        install()
        h.down()


def case_stop_slot():
    h.case("stop_slot: through the supervisor, without an error screen")
    reset_state()
    install()
    volume(SEAMS, ("clock", "ticker"))
    sh = shell()
    fg, wk = occupants()
    press(sh, HOME)
    check(sh.stop_slot(WK, wk), "stop_slot returns once the worker is gone")
    n = stops(sh, WK, wk)
    check(z.occupant(WK) == 0 and n and n[0][3] == REQUESTED,
          "stop_slot stops the instance through the supervisor (%r)" % (n,))
    check(sh.procs[WK] is None and sh.wk_gen == 0 and sh.mode == "launcher", "the shell forgets it")
    check(select(sh, "clock"), "clock listed")
    press(sh, A)
    fg = z.occupant(FG)
    check(sh.mode == "app" and sh.procs[FG].pkg_id == "clock", "the clock runs again")
    check(sh.stop_slot(FG, fg) and z.occupant(FG) == 0, "stop_slot stops the foreground")
    text = last_shell_text()
    check(sh.mode == "launcher" and sh.reason == "" and "clock " not in text.split(" FG ")[0],
          "stop_slot without an error screen (%r)" % text)
    e = ev(sh, "fg_stopped")
    check(e is not None and e[1].get("expected"), "the stop is recorded as expected")
    h.down()
    h.case("stop_slot: a worker that does not stop")
    volume(SEAMS, ("clock", "ticker"))
    sh = shell()
    wk = z.occupant(WK)
    undo = stuck(WK)
    t0 = z._ticks_ms()
    try:
        ok = sh.stop_slot(WK, wk)
    finally:
        undo()
    check(not ok and z.occupant(WK) == wk and 3000 <= z._ticks_ms() - t0 <= 3100,
          "stop_slot gives up after STOP_MS (%r, %d ms)" % (ok, z._ticks_ms() - t0))
    h.down()


def owner_with_worker():
    """Boots Owner and has it spawn its own worker through OWNED_REF."""
    volume(SEAMS, ("owner", None))
    sh = shell()
    fg = z.occupant(FG)
    check(sh.mode == "app" and sh.procs[FG].pkg_id == "owner", "Owner runs")
    press(sh, A)
    run(sh, 100)
    out = z.modules(FG)["main"].OUT[0]
    w = z.occupant(WK)
    check(out and out[0] == w and w > 0 and z.phase(WK) == RUNNING, "OWNED_REF: a spawn from Owner (%r)" % (out,))
    return sh, fg, w


def case_owned():
    h.case("OWNED_REF: a foreground owns its own package's worker only")
    reset_state()
    install()
    sh, fg, w = owner_with_worker()
    launch = z._s["launches"][-1]
    check(z.owner(WK) == fg, "owner(WORKER) is the foreground's generation")
    check(launch[0] == WK and launch[2] == OWNED_REF and launch[3] == "/system/apps/owner" and launch[4] == "bg.py",
          "the owned worker is Owner's bg.py (%r)" % (launch,))
    p = sh.procs[WK]
    check(p is not None and p.owner_gen == fg and p.pkg_id == "owner" and sh.wk_gen == w,
          "the shell records the owned worker (%r)" % (p,))
    check(sh.affected("owner") == [(FG, fg, "foreground"), (WK, w, "worker owned by Owner")],
          "affected(): the foreground and its worker (%r)" % (sh.affected("owner"),))
    check(sh.affected("clock") == [] and sh.affected(None) == [], "affected(): nothing for another package")
    press(sh, HOME)
    check(sh.affected("owner")[0] == (FG, fg, "held foreground"), "affected(): a held foreground")
    check(select(sh, "loner"), "loner listed")
    press(sh, A)
    n = stops(sh, WK, w)
    check(z.occupant(WK) == 0 and n and n[0][3] == OWNER_STOPPED, "the owned worker stops on replace (%r)" % (n,))
    loner = z.occupant(FG)
    check(sh.mode == "app" and sh.procs[FG].pkg_id == "loner", "loner runs")
    launches = len(z._s["launches"])
    press(sh, A)
    run(sh, 100)
    new = z._s["launches"][launches:]
    check(not any(l[3] == "/system/apps/owner" for l in new) and z.occupant(WK) == 0,
          "a foreground without a worker cannot start another package's worker (%r)" % (new,))
    gen = z.modules(FG)["main"].OUT[0]
    failed = gen and stops(sh, WK, gen[0])
    check(failed and failed[0][3] == START_FAILED, "its spawn fails to start (%r)" % (failed,))
    check(z.occupant(FG) == loner and z.phase(FG) == RUNNING, "and loner keeps running")
    h.down()
    h.case("OWNED_REF: an independent worker is not owned")
    volume(SEAMS, ("clock", "ticker"))
    sh = shell()
    check(z.owner(WK) == 0 and sh.procs[WK].owner_gen == 0 and sh.affected("ticker") == [(WK, z.occupant(WK), "worker")],
          "owner(WORKER) is 0 and affected() names the worker")
    h.down()


def launch_of(gen):
    """The _zeniba stand-in's record (slot, gen, ref, root, entry) of the
    worker launch gen, or None."""
    for l in z._s["launches"]:
        if l[0] == WK and l[1] == gen:
            return l
    return None


def case_refs():
    h.case("references 1 and 2: cleared once the shell's launches are acknowledged")
    reset_state()
    install()
    volume(SEAMS, ("owner", "ticker"))
    sh = shell()
    reg = z._s["registry"]
    check(reg[0] == ("/system/apps/owner", "") and reg[1] == ("/system/apps/ticker", ""),
          "references 1 and 2 are cleared after the boot launches (%r)" % (reg[:3],))
    check(sh.mode == "app" and z.phase(FG) == RUNNING and z.phase(WK) == RUNNING, "Owner and Ticker run")
    check(sh.stop_slot(WK, z.occupant(WK)), "the worker slot is freed")
    out = z.modules(FG)["main"].OUT[0]
    for ref, key in ((2, B), (1, UP)):
        press(sh, key)
        run(sh, 50)
        gen = out[-1] if out else 0
        n = gen > 0 and stops(sh, WK, gen)
        l = launch_of(gen)
        check(n and n[0][3] == START_FAILED and n[0][4] >> 24 == VALUE_ERROR and l is not None and l[2] == ref
              and l[4] == "" and z.occupant(WK) == 0,
              "a guest's spawn_worker(%d) fails to start and runs no code: references 1 and 2 are cleared (%r %r)"
              % (ref, n, l))
    press(sh, A)
    run(sh, 50)
    gen = out[-1]
    l = launch_of(gen)
    check(gen > 0 and z.occupant(WK) == gen and z.phase(WK) == RUNNING and l[2] == OWNED_REF
          and l[3:] == ("/system/apps/owner", "bg.py") and z.owner(WK) == z.occupant(FG),
          "spawn_worker(OWNED_REF) still starts Owner's own worker (%r)" % (l,))
    check(z.occupant(FG) and z.phase(FG) == RUNNING and sh.mode == "app", "and Owner keeps running")
    # A launcher launch uses its reference again and clears it after.
    press(sh, HOME)
    check(select(sh, "clock"), "clock listed")
    press(sh, A)
    check(sh.mode == "app" and sh.procs[FG].pkg_id == "clock" and z.phase(FG) == RUNNING
          and reg[0] == ("/system/apps/clock", ""), "a launcher launch re-registers reference 1, then clears it (%r)"
          % (reg[0],))
    h.down()


def case_deleting():
    h.case("busy_begin(): the shell's launch() and start_defaults() refuse")
    reset_state()
    install(zeniba_procman=procman)
    volume(SEAMS, ("clock", None))
    sh = shell()
    import zeniba_packages as zp

    fg = z.occupant(FG)
    regs, before = len(z._s["registrations"]), len(ST["before"])
    sh.busy_begin()
    check(sh.busy(), "busy() inside the section")
    ok = sh.launch(zp.find("ticker"), "worker")
    ok2 = sh.launch(zp.find("crasher"), "foreground")
    ok3 = sh.start_defaults()
    check(ok is False and ok2 is False and ok3 is False,
          "launch() and start_defaults() refuse while busy_begin() is open")
    check(len(z._s["registrations"]) == regs and len(ST["before"]) == before and z.occupant(FG) == fg
          and z.occupant(WK) == 0 and sh.ops == 1,
          "and do nothing: no registration, hook, launch or busy count (%r)" % (z._s["registrations"][regs:],))
    press(sh, HOME)
    check(select(sh, "crasher"), "crasher listed")
    press(sh, A)
    check(sh.mode == "launcher" and z.occupant(FG) == fg and sh.message == "Busy; try again",
          "a launch from the launcher is refused too (%r)" % sh.message)
    sh.busy_end()
    sh.busy_end()
    check(not sh.busy() and sh.ops == 0, "busy_end() closes it; an extra busy_end() is ignored")
    check(sh.launch(zp.find("ticker"), "worker") and z.phase(WK) == RUNNING, "launch() works again")
    h.down()


def case_owned_window():
    h.case("start_defaults with a live foreground: it cannot obtain the new package's worker")
    reset_state()
    install()
    volume(SEAMS, ("grabber", None))
    sh = shell()
    check(sh.mode == "app" and sh.procs[FG].pkg_id == "grabber" and z.phase(FG) == RUNNING, "Grabber runs")
    run(sh, 20)
    out = z.modules(FG)["main"].OUT
    import zeniba_settings

    zeniba_settings.save("owner", "badworker")
    # Armed now, Grabber runs from the first run() of start_defaults(): the
    # saved worker's start, which fails and frees the slot.
    z.post(FG, z.occupant(FG), 0x4300, 0)
    sh.start_defaults()
    # Its spawn is accepted once the failed worker has left the slot.
    gen = out[-1] if out else 0
    check(gen > 0, "Grabber's OWNED_REF spawn was accepted while the saved worker started (%r)" % (out[-3:],))
    n = stops(sh, WK, gen)
    check(launch_of(gen) is None and n and n[0][3] == START_FAILED and n[0][4] >> 24 == 0xF0,
          "the earlier foreground cannot obtain the new package's worker: OWNED_REF names nothing yet (%r %r)"
          % (launch_of(gen), n))
    check(sh.mode == "app" and sh.procs[FG].pkg_id == "owner" and z.phase(FG) == RUNNING, "Owner replaced it")
    press(sh, A)
    run(sh, 50)
    gen = z.modules(FG)["main"].OUT[0][-1]
    l = launch_of(gen)
    check(gen > 0 and l is not None and l[3:] == ("/system/apps/owner", "bg.py") and z.owner(WK) == z.occupant(FG),
          "Owner itself gets its worker through OWNED_REF (%r)" % (l,))
    h.down()


def case_resume():
    h.case("resume(): EV_RESUMED after a Home hold")
    reset_state()
    install()
    volume(SEAMS, ("owner", None))
    sh = shell()
    out = z.modules(FG)["main"].OUT[1]
    check(sh.resume() and out == [] and sh.mode == "app", "resume() is True for a running foreground, with no event")
    run(sh, 20)
    check(out == [], "a foreground that was not held gets no EV_RESUMED (%r)" % (out,))
    press(sh, HOME)
    check(z.phase(FG) == HELD and sh.mode == "launcher", "Owner is held")
    check(sh.resume() and z.phase(FG) == RUNNING and sh.mode == "app", "resume() ends the hold")
    run(sh, 20)
    check(out == [0], "the resumed foreground receives EV_RESUMED once (%r)" % (out,))
    sh.stop_slot(FG, z.occupant(FG))
    check(not sh.resume(), "resume() is False with no foreground")
    h.down()


def case_stop_package():
    h.case("stop_package: a held foreground and the worker it owns")
    reset_state()
    install()
    sh, fg, w = owner_with_worker()
    press(sh, HOME)
    check(z.phase(FG) == HELD, "Owner is held")
    check(sh.stop_package("owner"), "stop_package returns True")
    check(occupants() == (0, 0) and sh.affected("owner") == [], "both slots are free")
    nf, nw = stops(sh, FG, fg), stops(sh, WK, w)
    check(nf and nf[0][3] == REQUESTED and nw and nw[0][3] == OWNER_STOPPED,
          "the foreground stopped by request, its worker with it (%r %r)" % (nf, nw))
    check(sh.mode == "launcher" and "stopped" not in last_shell_text() and not sh.busy(),
          "no error screen, nothing busy (%r)" % last_shell_text())
    h.down()


def case_quiesce():
    h.case("quiesce, then start_defaults: higher generations and a restarted network")
    install()
    volume(SEAMS, ("clock", "ticker"), wifi=WIFI)
    dev.RADIO["up_after"] = 500
    sh = shell()
    run(sh, 700)
    fg, wk = occupants()
    check(fg and wk and sh.net_note == "up", "the clock, a worker and the link are up (%r)" % sh.net_note)
    joins = len([e for e in dev.log if e[0] == "join"])
    check(sh.quiesce(), "quiesce returns True")
    check(occupants() == (0, 0) and sh.svc is None and sh.net_note == "off" and dev.log[-1][0] == "leave",
          "both slots empty, transfers ended and the link off")
    check(sh.mode == "launcher" and sh.reason == "", "no error screen (%r)" % sh.reason)
    sh.start_defaults()
    nfg, nwk = occupants()
    check(nfg > fg and nwk > wk and z.phase(FG) == RUNNING and z.phase(WK) == RUNNING,
          "start_defaults: strictly higher generations (%d>%d, %d>%d)" % (nfg, fg, nwk, wk))
    check(sh.mode == "app" and sh.procs[FG].gen == nfg and sh.procs[WK].gen == nwk, "the defaults run")
    check(sh.svc is not None and len([e for e in dev.log if e[0] == "join"]) == joins + 1, "the network restarted")
    t0 = z._ticks_ms()
    run(sh, 1200)
    check(sh.net_note == "up" and len(clock_seconds(since=t0)) >= 1,
          "link up again, clock ticking (%r %r)" % (sh.net_note, clock_seconds(since=t0)))
    dev.RADIO["up_after"] = 0
    h.down()
    h.case("quiesce: refused while a slot does not stop")
    volume(SEAMS, ("clock", "ticker"), wifi=WIFI)
    sh = shell()
    wk = z.occupant(WK)
    polls = record_polls(sh)
    start = z._ticks_ms()
    undo = stuck(WK)
    try:
        ok = sh.quiesce()
    finally:
        undo()
    check(not ok, "quiesce reports a slot that did not stop")
    check(z.occupant(WK) == wk and sh.svc is not None, "the worker and the network are left running")
    check_poll_gap("stop", start, polls)
    h.down()

    h.case("quiesce: retry the same service after shutdown raises")
    volume(SEAMS, ("clock", "ticker"), wifi=WIFI)
    sh = shell()
    run(sh, 700)
    svc = sh.svc
    shutdown = svc.shutdown
    attempts = []

    def fail_once():
        attempts.append(occupants())
        if len(attempts) == 1:
            raise RuntimeError("injected shutdown failure")
        shutdown()

    svc.shutdown = fail_once
    check(not sh.quiesce(), "quiesce reports the shutdown exception")
    check(attempts == [(0, 0)] and sh.svc is svc and sh.net_note == "up",
          "slots stopped and the service retained for retry")
    check(sh.quiesce(), "second quiesce succeeds")
    check(attempts == [(0, 0), (0, 0)] and sh.svc is None and sh.net_note == "off"
          and dev.log[-1][0] == "leave", "retry shuts down the same service")
    h.down()


def record_polls(sh):
    polls = []
    poll = sh.svc.poll

    def timed_poll():
        polls.append(z._ticks_ms())
        poll()

    sh.svc.poll = timed_poll
    return polls


def check_poll_gap(waiter, start, polls):
    end = z._ticks_ms()
    check(end - start == 3000, "%s waiter spans 3 s" % waiter)
    times = [start] + polls + [end]
    gap = max(b - a for a, b in zip(times, times[1:]))
    print("%s waiter: maximum network poll gap %d ms" % (waiter, gap))
    check(gap < 50, "%s waiter network poll gap %d ms is below 50 ms" % (waiter, gap))


def case_register_poll():
    h.case("register: network stays serviced while a package cannot register")
    volume(SEAMS, ("clock", "ticker"), wifi=WIFI)
    sh = shell()
    polls = record_polls(sh)
    register = z.register_package

    def busy(*args):
        raise OSError(16)  # EBUSY, as while a launch is pending

    z.register_package = busy
    start = z._ticks_ms()
    try:
        why = sh.register(1, "/system/apps/clock", "main.py")
    finally:
        z.register_package = register
    check(why == "another program is still starting; try again", "registration times out")
    check_poll_gap("register", start, polls)
    h.down()


def case_busy():
    h.case("busy(): a pending launch")
    reset_state()
    install(zeniba_procman=procman)
    volume(SEAMS, ("clock", None))
    sh = shell()
    check(not sh.busy(), "idle once the clock runs")
    check(sh.register(2, "/system/apps/ticker", "worker.py") is None, "registered")
    gen = z.spawn_worker(2)
    check(gen > 0 and sh.busy(), "busy() while a worker launch is pending")
    run(sh, 20)
    check(z.phase(WK) == RUNNING and not sh.busy(), "idle once it started")
    press(sh, HOME)
    check(select(sh, "crasher"), "crasher listed")
    press(sh, A)
    check(ST["before"][-1] == ("foreground", "crasher", True), "busy() inside a launch (%r)" % (ST["before"][-1],))
    install()
    h.down()


def case_owned_format_disk():
    h.case("format from the launcher with an owned worker: both slots empty before the first write")
    install()
    sh, fg, w = owner_with_worker()
    seen, _w0 = live_format(sh)
    check(seen is not None and seen["fg"] == 0 and seen["wk"] == 0 and seen["writes"] == 0,
          "both slots empty before the first format write (%r)" % (seen,))
    h.down()
    h.case("USB disk mode from the launcher with an owned worker: both slots empty first")
    sh, fg, w = owner_with_worker()
    press(sh, HOME)
    check(select(sh, "USB disk mode"), "listed")
    try:
        press(sh, A)
        check(False, "disk mode did not reset")
    except SystemExit:
        pass
    stopped = ev(sh, "stopped_all")
    check(stopped is not None and stopped[1]["fg"] == 0 and stopped[1]["wk"] == 0 and zdc._sim_log()[3] == 1,
          "both slots empty before the disk-mode reset")
    h.down()


def dash():
    return z.modules(FG)["main"].OUT


def case_ipc():
    h.case("zeniba_ipc stand-in: requests, limits, held client, PEER_GONE, TIMEOUT")
    install()
    volume(SEAMS, ("dash", "weather"))
    sh = shell()
    import zeniba_ipc as ipc

    press(sh, A)
    run(sh, 20)
    press(sh, A)
    run(sh, 20)
    got = dash()["got"]
    check(len(got) == 2 and got[0][1] == ipc.OK and got[0][2] == got[1][2] == "{'t': [1, 2]}",
          "two round trips, copied by value (%r)" % (got,))
    st = z.stats()["ipc"]
    check(len(st) == 16 and st[0] == 1 and st[2] == 2 and st[4] == 2 and st[5] == 2,
          "stats()['ipc'] counts registrations, requests, replies and results (%r)" % (st,))
    press(sh, B)
    run(sh, 20)
    sent = dash()["sent"][2:]
    check(len(sent) == 5 and all(r > 0 for r in sent[:4]) and sent[4] == ipc.LIMIT,
          "OUTSTANDING requests, then LIMIT (%r)" % (sent,))
    press(sh, HOME)
    check(z.phase(FG) == HELD, "dash is held")
    check(sh.stop_slot(WK, z.occupant(WK)), "the weather worker stops")
    run(sh, 50)
    check(len(dash()["got"]) == 2 and z.queued(FG) >= 1,
          "endings wait while the client is held (queued %d)" % z.queued(FG))
    check(sh.resume(), "resume")
    run(sh, 50)
    gone = [g for g in dash()["got"][2:] if g[1] == ipc.PEER_GONE]
    check(len(gone) == 4 and z.queued(FG) == 0, "PEER_GONE for each request after resume (%r)" % (dash()["got"],))
    press(sh, A)
    press(sh, DOWN)
    check(dash()["sent"][-1] == ipc.MISSING and dash()["err"] == ["ValueError"], "MISSING, and an oversize value refused")
    press(sh, HOME)
    check(select(sh, "weather"), "weather listed")
    press(sh, B)
    check(z.phase(WK) == RUNNING, "a new weather worker")
    sh.resume()
    press(sh, UP)
    run(sh, 400)
    check(dash()["got"][-1][1] == ipc.TIMEOUT, "TIMEOUT when the server does not answer (%r)" % (dash()["got"][-1],))
    h.down()


def case_rtc():
    h.case("_zeniba_board.rtc_set")
    board._reset(rtc_status=1)
    check(board.rtc()[0] == 1, "unset clock")
    check(board.rtc_set("2027-01-02 03:04:05") == 0, "set")
    st, t = board.rtc()
    check(st == 0 and t == (2027, 1, 2, 3, 4, 5, 6), "read back with its weekday (%r)" % (t,))
    z._advance(86400 * 1000 + 1000)
    check(board.rtc()[1][:6] == (2027, 1, 3, 3, 4, 6), "the date rolls over (%r)" % (board.rtc()[1],))
    check(board.rtc_set("2028-02-29T23:59:59\n") == 0 and board.rtc()[1][:3] == (2028, 2, 29), "T and a newline")
    for bad in ("2027-02-29 00:00:00", "2100-01-01 00:00:00", "2027-13-01 00:00:00", "2027-01-01 24:00:00",
                "2027-01-01 00:00:0", "2027-01-01 00:00:00x"):
        try:
            board.rtc_set(bad)
            check(False, "accepted %r" % bad)
        except ValueError:
            pass
    check(len(board._state["rtc_sets"]) == 2, "malformed times are refused")


case_extensions()
case_stop_slot()
case_owned()
case_refs()
case_deleting()
case_owned_window()
case_resume()
case_stop_package()
case_quiesce()
case_register_poll()
case_busy()
case_owned_format_disk()
case_ipc()
case_rtc()
h.finish("seams")

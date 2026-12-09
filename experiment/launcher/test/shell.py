# SPDX-License-Identifier: Apache-2.0
#
# U01 host fixture: boot, launcher and recovery through the image's own
# entry point, on the pinned unix port.
#
#   micropython -X heapsize=96M shell.py <src> <fakes> <volumes test dir>
#
# <src> holds what the U01 image freezes: _boot_fat.py, main.py and the
# S02-S06 modules with zeniba_shell. <fakes> holds the S05 rp2.Flash (with
# the S02 fake beside it as rp2_s02.py), the generated _zeniba_flash and
# the U01 stand-ins: _zeniba (dispatcher around the real Rust supervisor
# _zsv and loader _zltest), _zeniba_board, _zeniba_net, _thread and
# zeniba_net_device. Every boot runs the image's _boot_fat.py; the shell
# then boots exactly as main.py makes it, with the virtual clock of the
# _zeniba stand-in and the recovery gesture injected. Packages are real
# folders on the public FAT, discovered by zeniba_packages and launched by
# zeniba_loader.c. Prints "shell: ok".
import sys

sys.path.insert(0, sys.argv[3])

import s03_harness as h  # noqa: E402
from s03_harness import check  # noqa: E402
import _zeniba as z  # noqa: E402
import _zeniba_board as board  # noqa: E402
import _zeniba_disk as zdc  # noqa: E402
import _zeniba_net  # noqa: E402
import rp2  # noqa: E402
import zeniba_net_device as dev  # noqa: E402

h.MODULES = h.MODULES + ("zeniba_disk",)
EXTRA = ("zeniba_packages", "zeniba_wifi", "zeniba_net", "zeniba_shell")
FG, WK = 0, 1
A, B, C, UP, DOWN, HOME = board.A, board.B, board.C, board.UP, board.DOWN, board.HOME
RUNNING, HELD = 2, 3
EV_BUTTONS = 0x4201

CLOCK = b"""import _zeniba as z
import _zeniba_board as b
OUT = [0, None, []]


def draw():
    st, t = b.rtc()
    s = "%02d:%02d:%02d" % (t[3], t[4], t[5])
    b.fill(0, 0, b.WIDTH, b.HEIGHT, 0)
    b.text(16, 50, s, 3, 0xFFFF)
    b.present()
    OUT[0] += 1
    OUT[1] = s


def tick(ctx, h):
    draw()


def start(ctx):
    draw()
    z.after(1000, tick, 1000)


def on_event(ctx, kind, arg):
    if kind == 0x4201:
        OUT[2].append(arg)
"""

RAISER = b"""import _zeniba_board as b


def start(ctx):
    raise ValueError("raiser never starts")


def on_event(ctx, kind, arg):
    pass
"""

CRASHER = b"""import _zeniba as z
import _zeniba_board as b


def tick(ctx, h):
    raise ValueError("crasher fails after start")


def start(ctx):
    b.fill(0, 0, b.WIDTH, b.HEIGHT, 0)
    b.text(4, 50, "CRASHER", 2, 0xFFFF)
    b.present()
    z.after(500, tick)


def on_event(ctx, kind, arg):
    pass
"""

EXITER = b"""import _zeniba as z


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    return z.EXIT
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

BADWORKER = b"""import _zeniba as z


def start(ctx):
    z.after(100, start)
    raise RuntimeError("bad worker")


def on_event(ctx, kind, arg):
    pass
"""


def app(n):
    return ("""import _zeniba_board as b
NAME = "APP %02d"


def start(ctx):
    b.fill(0, 0, b.WIDTH, b.HEIGHT, 0)
    b.text(4, 50, NAME, 2, 0xFFFF)
    b.present()


def on_event(ctx, kind, arg):
    pass
""" % n).encode()


BASE = {
    "apps/clock/main.py": CLOCK,
    "apps/ticker/app.json": b'{"worker": "worker.py", "name": "Ticker"}',
    "apps/ticker/worker.py": TICKER,
    "apps/badworker/app.json": b'{"worker": "w.py"}',
    "apps/badworker/w.py": BADWORKER,
    "apps/raiser/main.py": RAISER,
    "apps/crasher/main.py": CRASHER,
    "apps/exiter/main.py": EXITER,
    "apps/eink/app.json": b'{"display": {"width": 296, "height": 128, "format": "mono1"}}',
    "apps/eink/main.py": app(99),
    "apps/badjson/app.json": b"{not json",
    "apps/badjson/main.py": app(98),
    "apps/combo/app.json": b'{"name": "Combo", "foreground": "ui.py", "worker": "bg.py"}',
    "apps/combo/ui.py": app(97),
    "apps/combo/bg.py": TICKER,
}
MANY = 12
WIFI = b'{"v": 1, "selected": "lab-net", "networks": [{"ssid": "lab-net", "key": "synthetic-key-1"}]}'


class Log:
    def __init__(self):
        self.lines = []

    def __call__(self, s):
        self.lines.append(s)

    def has(self, part):
        return any(part in s for s in self.lines)


class Stop(Exception):
    pass


def dirs_of(files):
    out = []
    for name in files:
        parts = name.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            d = "/".join(parts[:i])
            if d not in out:
                out.append(d)
    return out


def volume(files, selection=None, wifi=None, many=0):
    files = dict(files)
    for i in range(many):
        files["apps/app%02d/main.py" % i] = app(i)
    if wifi is not None:
        files["wifi.json"] = wifi
    h.make_vendor_fat(files, dirs_of(files))
    if selection is not None:
        b = boot()
        b.st.save(*selection)
        h.down()


def _fresh(_b):
    # After the S03 modules are re-imported and before anything is
    # unmounted: the U01 image's other frozen modules, fresh.
    for m in EXTRA:
        __import__(m)


def boot(disk=False):
    """A reset: fresh module state, the S05 boot kind, then _boot_fat.py."""
    for m in EXTRA:
        sys.modules.pop(m, None)
    zdc._sim(disk, True, True)
    return h.boot(_fresh)


def shell(held=0, disk=False):
    """Boots and runs main.py's zeniba_shell.main() up to its loop."""
    boot(disk)
    z._clear()
    board.reset()
    dev.log[:] = []
    _zeniba_net.inits[0] = 0
    import zeniba_shell

    zeniba_shell._ticks = z.ticks_ms
    zeniba_shell._boot_buttons = lambda: held
    log = Log()
    sh = zeniba_shell.Shell(log=log, console=log)
    sh.boot()
    sh.logged = log
    return sh


def ev(sh, name, n=1):
    """The n-th event called name: (time, fields), or None."""
    seen = 0
    for e in sh.events:
        if e[0] == name:
            seen += 1
            if seen == n:
                return e[1], e[2]
    return None


def at(sh, name):
    e = ev(sh, name)
    return None if e is None else e[0]


def run(sh, ms):
    sh.loop(ms // 5)


def press(sh, mask, steps=2):
    board.press(mask)
    sh.loop(steps)


def select(sh, label):
    labels = [i.label for i in sh.items]
    if label not in labels:
        return False
    for _ in range((labels.index(label) - sh.sel) % len(labels)):
        press(sh, DOWN, 1)
    return sh.items[sh.sel].label == label


def shell_frames(since=0):
    return [f[2] for f in board.frames("shell", since)]


def last_shell_text():
    fs = shell_frames()
    return " ".join(fs[-1]) if fs else ""


def clock_seconds(since=0, until=None):
    """Distinct times the clock drew from slot 0."""
    out = []
    for t, who, texts in board.state["frames"]:
        if t < since or (until is not None and t > until) or not isinstance(who, tuple) or who[0] != FG:
            continue
        for s in texts:
            if len(s) == 8 and s[2] == ":" and s not in out:
                out.append(s)
    return out


def worker_out():
    m = z.modules(WK)
    return None if m is None or "worker" not in m else m["worker"].OUT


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
    regs = z._s["registrations"]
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
        frames = [f for f in board.state["frames"] if isinstance(f[1], tuple) and f[1][0] == FG]
        if sh.mode == "app" and frames and "APP %02d" % i in frames[-1][2]:
            ok += 1
        press(sh, HOME)
    check(ok == MANY, "all %d extra packages launched from the launcher (%d)" % (MANY, ok))
    after_run = [r for r in z._s["registrations"] if r[3]]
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
    check(z._s["inits"] == 0 and board.state["inits"] == 1, "no runtime, display only")
    h.down()


def disk_boot():
    import zeniba_disk  # noqa: F401  (fresh after boot)

    sh = [None]

    def stop(ms):
        raise Stop()

    try:
        boot(True)
        z._clear()
        board.reset()
        import zeniba_disk
        import zeniba_shell

        zeniba_disk._sleep = stop
        zeniba_shell._ticks = z.ticks_ms
        zeniba_shell._boot_buttons = lambda: 0
        s = zeniba_shell.Shell(log=Log())
        sh[0] = s
        s.boot()
    except Stop:
        pass
    return sh[0]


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
    check(_zeniba_net.inits[0] == 1, "the network stack initialised once")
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
    import zeniba_volumes as zv

    check(zv.public_available(), "the public volume mounts")
    check(h.digest(h.PRIVATE) == priv, "private partition byte-identical")
    h.down()


def stuck(slot):
    """Makes the supervisor stop of one slot never complete, as with a
    callback that never returns. Returns the undo."""
    real = z.stop

    def stop(s, gen):
        return 0 if s == slot else real(s, gen)

    z.stop = stop

    def undo():
        z.stop = real

    return undo


def to_recovery(sh, item):
    """Home, then the launcher's "Storage and recovery", then item."""
    if sh.mode == "app":
        press(sh, HOME)
    check(select(sh, "Storage and recovery"), "Storage and recovery listed")
    press(sh, A)
    labels = [i[0] for i in sh.recovery_items]
    check(sh.mode == "recovery" and item in labels, "recovery offers %r (%r)" % (item, labels))
    for _ in range((labels.index(item) - sh.sel) % len(labels)):
        press(sh, DOWN)


def live_format(sh):
    """Formats the public volume from the launcher's recovery. Returns what
    the shell had stopped when zeniba_volumes.format_public() was first
    called (None if it never was) and the write count before the confirm."""
    import zeniba_volumes as zv

    to_recovery(sh, "Format the app volume")
    press(sh, A)
    check(sh.mode == "confirm", "format asks first")
    w0 = h.writes()
    seen = [None]
    real = zv.format_public

    def spy(confirm, log=print):
        if seen[0] is None:
            seen[0] = {"fg": z.occupant(FG), "wk": z.occupant(WK), "writes": h.writes() - w0,
                       "leave": any(e[0] == "leave" for e in dev.log), "svc": sh.svc is not None}
        return real(confirm, log)

    zv.format_public = spy
    try:
        for _ in range(3):
            press(sh, B)
    finally:
        zv.format_public = real
    return seen[0], w0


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
h.finish("shell")

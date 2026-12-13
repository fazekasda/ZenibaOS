# SPDX-License-Identifier: Apache-2.0
#
# U02 fixture: the process manager and the Home hook (docs/process-manager.md).
#
#   micropython -X heapsize=96M procman.py <src> <fakes> <volumes test dir>
#
# Prints "procman: ok".
import shellkit
from shellkit import (A, B, BASE, C, DOWN, FG, HELD, HOME, RUNNING, TICKER, UP, WK, board, check,  # noqa: F401
                      h, last_shell_text, press, run, select, shell, shell_frames, stuck, volume, z)

# The boot unmounts the host root, so the shell cannot import a module from
# <src> later: shellkit.boot() imports the names in EXTRA fresh, before that.
TASK_MODULES = ("zeniba_procman",)
shellkit.EXTRA = shellkit.EXTRA + TASK_MODULES

STARTED, STOPPED = 1, 2
REQUESTED, OWNER_STOPPED, REPLACED = 1, 3, 4
EV_BUTTONS, EV_RESUMED = 0x4201, 0x4202

# A foreground with a 100 ms timer. A spawns its own worker (OWNED_REF 3).
# Every other event is recorded in OUT["events"] with in_cb set while the
# callback runs. B is a long callback: it advances the virtual clock by
# 400 ms, and the first B event also presses HOME from inside the callback.
HOLDER = b"""import _zeniba as z
import _zeniba_board as b
OUT = {"ticks": 0, "events": [], "in_cb": False, "spawned": []}


def tick(ctx, h):
    OUT["ticks"] += 1


def start(ctx):
    z.after(100, tick, 100)


def on_event(ctx, kind, arg):
    if kind == 0x4201 and arg & 0x10:
        OUT["spawned"].append(z.spawn_worker(3))
        return
    OUT["in_cb"] = True
    OUT["events"].append((kind, arg))
    if kind == 0x4201 and arg & 0x08:
        if len(OUT["events"]) == 1:
            b._press(0x20)
        z._advance(400)
    OUT["in_cb"] = False
"""

FILES = dict(BASE)
FILES.update({
    "apps/holder/app.json": b'{"name": "Holder", "foreground": "main.py", "worker": "bg.py"}',
    "apps/holder/main.py": HOLDER,
    "apps/holder/bg.py": TICKER,
})


def procman():
    import zeniba_procman

    return zeniba_procman


def boot_holder(worker=None):
    """Boots with Holder saved as the foreground and worker (a package
    name or None) as the worker."""
    volume(FILES, selection=("holder", worker))
    sh = shell()
    check(sh.procs[FG] is not None and sh.procs[FG].pkg_id == "holder", "Holder runs")
    return sh


def spawn_owned(sh):
    """A on Holder: it spawns its own worker. Returns the worker's gen."""
    press(sh, A)
    run(sh, 100)
    w = z.occupant(WK)
    check(w > 0 and z.owner(WK) == z.occupant(FG), "Holder owns worker %d" % w)
    return w


def stops(sh, slot, gen):
    return [n for n in sh.notices if n[0] == STOPPED and n[1] == slot and n[2] == gen]


def open_procs(sh):
    """From the app or the launcher: the Processes row, then A."""
    if sh.mode == "app":
        press(sh, HOME)
    elif sh.mode != "launcher":
        sh.open_launcher("")
    check(select(sh, "Processes"), "launcher lists Processes")
    press(sh, A)
    check(sh.mode == "procs", "Processes opens its screen (%r)" % sh.mode)


def case_attach():
    h.case("attach: zeniba_procman attaches and adds row 100")
    sh = boot_holder()
    check("zeniba_procman" in sh.extensions, "extension attached (%r)" % (sh.extensions,))
    labels = [r[2] for r in sh.rows]
    check(labels == ["Processes", "USB disk mode", "Storage and recovery"], "rows in order (%r)" % (labels,))


def case_display():
    h.case("processes: FG and WK with generation, package, phase and owner")
    sh = boot_holder()
    fg = z.occupant(FG)
    w = spawn_owned(sh)
    open_procs(sh)
    text = last_shell_text()
    check("FG Holder #%d" % fg in text and "held" in text, "FG line: Holder, its generation, held (%r)" % text)
    check("WK Holder #%d" % w in text and "owned by Holder" in text,
          "Processes shows the worker owned by Holder (%r)" % text)
    h.case("processes: an independent worker")
    sh = boot_holder("ticker")
    wk = z.occupant(WK)
    open_procs(sh)
    text = last_shell_text()
    check("WK Ticker #%d" % wk in text and "running independent" in text,
          "WK line: Ticker, running, independent (%r)" % text)
    press(sh, HOME)
    check(sh.mode == "launcher", "HOME returns to the launcher")


def case_stop():
    h.case("processes: B stops the selected worker through stop_slot(); REQUESTED, no error screen")
    sh = boot_holder("ticker")
    wk = z.occupant(WK)
    open_procs(sh)
    press(sh, DOWN)
    press(sh, B)
    run(sh, 100)
    n = stops(sh, WK, wk)
    check(n and n[0][3] == REQUESTED, "the worker stopped by request (%r)" % (n,))
    check(z.occupant(WK) == 0 and sh.mode == "procs" and "stopped" not in sh.reason,
          "worker stop: slot free, no error screen (%r %r)" % (sh.mode, sh.reason))
    h.case("processes: B on a free worker slot")
    press(sh, B)
    check("Nothing to stop" in last_shell_text() and z.occupant(WK) == 0 and sh.mode == "procs",
          "B on a free worker slot says Nothing to stop and changes nothing (%r)" % (last_shell_text(),))
    h.case("processes: a refused stop reports it and changes nothing")
    sh = boot_holder("ticker")
    wk = z.occupant(WK)
    open_procs(sh)
    press(sh, DOWN)
    real = z.stop
    z.stop = lambda slot, gen: -1
    try:
        press(sh, B)
        run(sh, 100)
    finally:
        z.stop = real
    check("#%d did not stop" % wk in last_shell_text(),
          "a refused stop says #%d did not stop (%r)" % (wk, last_shell_text()))
    check(z.occupant(WK) == wk and sh.mode == "procs",
          "a refused stop leaves the worker in its slot on the Processes screen (%r %r)" % (z.occupant(WK), sh.mode))
    h.case("processes: stopping the foreground stops the worker it owns")
    sh = boot_holder()
    fg = z.occupant(FG)
    w = spawn_owned(sh)
    open_procs(sh)
    press(sh, B)
    run(sh, 100)
    nf, nw = stops(sh, FG, fg), stops(sh, WK, w)
    check(nf and nf[0][3] == REQUESTED and nw and nw[0][3] == OWNER_STOPPED,
          "FG stopped by request, its worker OWNER_STOPPED (%r %r)" % (nf, nw))
    check(z.occupant(FG) == 0 and z.occupant(WK) == 0, "both slots free")
    check(sh.mode == "procs" and "stopped" not in sh.reason,
          "foreground stop: no error screen (%r %r)" % (sh.mode, sh.reason))
    check("Stopped #%d" % fg in last_shell_text(), "the screen says what stopped")


def hold_with_burst():
    """Holder with its owned worker gets three long B callbacks; the first
    presses HOME from inside its callback. Returns (sh, Holder's module,
    worker gen, seen), seen holding what the Home hook observed:
    (gen, phase, callback running, events run, events queued)."""
    sh = boot_holder()
    m = z.modules(FG)["main"]
    w = spawn_owned(sh)
    pm = procman()
    seen = []
    real = pm.measure

    def spy(sh_, gen):
        seen.append((gen, z.phase(FG), m.OUT["in_cb"], len(m.OUT["events"]), z.queued(FG)))
        return real(sh_, gen)

    pm.measure = spy
    try:
        gen = z.occupant(FG)
        # The first burst event runs now and presses HOME from inside its
        # callback; the other two are posted before the shell polls that
        # press, so they are still queued when the Home hook takes effect.
        z.post(FG, gen, EV_BUTTONS, B)
        sh.loop(1)                      # the long callback runs and presses HOME
        z.post(FG, gen, EV_BUTTONS, B)
        z.post(FG, gen, EV_BUTTONS, B)
        run(sh, 50)
    finally:
        pm.measure = real
    return sh, m, w, seen


def case_latch():
    h.case("Home: the hook runs once the foreground is held and its callback has returned")
    sh, m, w, seen = hold_with_burst()
    check(len(seen) == 1, "one Home took effect (%r)" % (seen,))
    gen, phase, in_cb, ran, queued = seen[0] if seen else (0, 0, True, 0, 0)
    check(phase == HELD, "the home hook runs with the foreground held (phase %d)" % phase)
    check(not in_cb, "no callback was running when the hook ran")
    check(ran == 1 and queued == 2,
          "one burst event ran before the hold and two wait queued (1 ran, 2 queued; saw %d ran, %d queued)"
          % (ran, queued))
    check(sh.mode == "launcher", "the launcher opened")
    t0 = m.OUT["ticks"]
    qmax = 0
    for _ in range(20):
        run(sh, 100)
        qmax = max(qmax, z.queued(FG))
    check(m.OUT["ticks"] == t0, "no timer callback runs while held")
    check(qmax <= 8, "queued events stay within the supervisor queue of 8 (max %d)" % qmax)
    check(z.occupant(WK) == w and z.owner(WK) == z.occupant(FG), "the owned worker keeps its generation while held")
    meas = procman().MEASURE
    last = meas[-1] if meas else {}
    check(last.get("gen") == gen and last.get("free", 0) > 0 and last.get("alloc", 0) > 0
          and len(last.get("ipc", ())) == 16
          and last.get("phase") == HELD and last.get("queued") == 2,
          "Home recorded the held phase, the two queued events, memory and the IPC counters (%r)" % (last,))


def case_pause_resume():
    h.case("pause/resume: A on the held foreground resumes the same instance")
    sh, m, w, seen = hold_with_burst()
    fg = z.occupant(FG)
    t0 = m.OUT["ticks"]
    open_procs(sh)
    press(sh, A)
    run(sh, 300)
    check(sh.mode == "app" and z.phase(FG) == RUNNING and z.occupant(FG) == fg, "the same foreground runs again")
    check(z.modules(FG)["main"] is m, "the same module instance: its state is kept")
    evs = m.OUT["events"]
    check(len([e for e in evs if e == (EV_BUTTONS, B)]) == 3 and evs[-1] == (EV_RESUMED, 0),
          "the burst order holds across the hold: [B, B, B, EV_RESUMED] with the two held events delivered after the resume (%r)" % (evs,))
    check(m.OUT["ticks"] > t0, "its timer runs again")
    check(z.occupant(WK) == w and z.owner(WK) == fg, "the owned worker kept its generation")
    h.case("pause/resume: A on a running foreground does nothing")
    sh.open_screen("procs")
    press(sh, A)
    check(sh.mode == "procs" and "Not held" in last_shell_text(),
          "A on a running foreground keeps the Processes screen (%r)" % (sh.mode,))
    h.case("pause/resume: A on the worker while the foreground is held resumes nothing")
    sh, m, w, seen = hold_with_burst()
    open_procs(sh)
    press(sh, DOWN)
    press(sh, A)
    check("Select FG to resume" in last_shell_text() and z.phase(FG) == HELD,
          "A on the worker while the foreground is held says Select FG to resume and keeps it held (%r phase %d)"
          % (last_shell_text(), z.phase(FG)))


def case_resume_row():
    h.case("resume row: A on the held package's row resumes the same instance")
    sh = boot_holder()
    m = z.modules(FG)["main"]
    fg = z.occupant(FG)
    w = spawn_owned(sh)
    press(sh, HOME)
    check(sh.mode == "launcher" and z.phase(FG) == HELD, "Home holds the foreground and opens the launcher")
    check(select(sh, "Holder"), "Holder listed")
    keys = sh.launcher_keys(sh.items[sh.sel])
    check(("A", "RESUME") in keys and ("A", "OPEN") not in keys,
          "the held row's A key reads RESUME, not OPEN (%r)" % (keys,))
    check("RESUME" in last_shell_text() and "OPEN" not in last_shell_text(),
          "the key strip shows RESUME (%r)" % (last_shell_text(),))
    check(("B", "BUSY", False) in keys, "B on the held row is unchanged while its worker runs (%r)" % (keys,))
    z.post(FG, fg, EV_BUTTONS, UP)
    z.post(FG, fg, EV_BUTTONS, UP)
    check(z.queued(FG) == 2, "two events queue while held (%d)" % z.queued(FG))
    t0 = m.OUT["ticks"]
    press(sh, A)
    run(sh, 300)
    check(sh.mode == "app" and z.phase(FG) == RUNNING and z.occupant(FG) == fg,
          "A resumes the held instance; the app is in front again (%r)" % (z.occupant(FG),))
    check(z.modules(FG)["main"] is m, "the same module instance: its state is kept")
    check(z.occupant(WK) == w and z.owner(WK) == fg, "the owned worker kept its generation and owner")
    check(not sh.procs[FG].held and z.queued(FG) == 0, "the hold ended and the queue drained")
    check(m.OUT["events"] == [(EV_BUTTONS, UP), (EV_BUTTONS, UP), (EV_RESUMED, 0)],
          "the queued events ran in order and then EV_RESUMED (%r)" % (m.OUT["events"],))
    check(m.OUT["ticks"] > t0, "its timer runs again")
    h.case("resume row: B on the held row still launches the worker")
    sh = boot_holder()
    press(sh, HOME)
    check(select(sh, "Holder"), "Holder listed")
    keys = sh.launcher_keys(sh.items[sh.sel])
    check(("B", "WORKER") in keys, "B reads WORKER while the worker slot is free (%r)" % (keys,))
    press(sh, B)
    run(sh, 100)
    wk = z.occupant(WK)
    check(wk > 0 and z.phase(WK) == RUNNING and z.owner(WK) == 0,
          "B on the held row launches an independent worker (%r)" % (wk,))
    check(z.phase(FG) == HELD and sh.mode == "launcher", "the foreground stays held")
    fg = z.occupant(FG)
    press(sh, A)
    run(sh, 50)
    check(sh.mode == "app" and z.occupant(FG) == fg and z.occupant(WK) == wk,
          "A resumes the same instance and keeps the worker (%r %r)" % (z.occupant(FG), z.occupant(WK)))
    h.case("resume row: another package's row still launches and replaces the held one")
    sh = boot_holder()
    fg = z.occupant(FG)
    press(sh, HOME)
    check(select(sh, "clock"), "clock listed")
    check(("A", "OPEN") in sh.launcher_keys(sh.items[sh.sel]), "another row reads OPEN")
    press(sh, A)
    run(sh, 100)
    nf = stops(sh, FG, fg)
    check(nf and nf[0][3] == REPLACED, "the held Holder is replaced (%r)" % (nf,))
    check(sh.mode == "app" and z.phase(FG) == RUNNING and z.occupant(FG) != fg, "clock runs in its place")
    h.case("resume row: the deletion guard refuses A on the held row too")
    sh = boot_holder()
    fg = z.occupant(FG)
    press(sh, HOME)
    check(select(sh, "Holder"), "Holder listed")
    sh.busy_begin()
    press(sh, A)
    check(sh.message == "Busy; try again" and sh.mode == "launcher" and z.phase(FG) == HELD,
          "A is refused while the section is open and the hold stays (%r)" % (sh.message,))
    sh.busy_end()
    press(sh, A)
    run(sh, 50)
    check(sh.mode == "app" and z.occupant(FG) == fg, "and resumes once it closes")
    h.case("resume row: A on a running foreground's row still opens a new instance")
    sh = boot_holder()
    fg = z.occupant(FG)
    sh.open_launcher("")
    check(select(sh, "Holder"), "Holder listed")
    check(("A", "OPEN") in sh.launcher_keys(sh.items[sh.sel]), "the row reads OPEN while the foreground runs")
    press(sh, A)
    run(sh, 100)
    nf = stops(sh, FG, fg)
    check(nf and nf[0][3] == REPLACED, "the running Holder is replaced (%r)" % (nf,))
    check(sh.mode == "app" and z.occupant(FG) != fg, "and a new instance runs in its place")


def case_switch():
    h.case("switching apps tears down the outgoing owner; an independent worker keeps its generation")
    sh = boot_holder()
    fg = z.occupant(FG)
    w = spawn_owned(sh)
    press(sh, HOME)
    check(select(sh, "clock"), "clock listed")
    press(sh, A)
    run(sh, 100)
    nf, nw = stops(sh, FG, fg), stops(sh, WK, w)
    check(nf and nf[0][3] == REPLACED and nw and nw[0][3] == OWNER_STOPPED,
          "Holder replaced, its worker OWNER_STOPPED (%r %r)" % (nf, nw))
    check(z.occupant(WK) == 0, "the worker slot is free")
    press(sh, HOME)
    check(select(sh, "Ticker"), "Ticker listed")
    press(sh, B)
    t = z.occupant(WK)
    check(t > 0 and z.owner(WK) == 0, "Ticker runs as an independent worker")
    check(select(sh, "Holder"), "Holder listed")
    press(sh, A)
    run(sh, 100)
    press(sh, HOME)
    check(select(sh, "clock"), "clock listed again")
    press(sh, A)
    run(sh, 100)
    check(z.occupant(WK) == t, "the independent worker keeps its generation across two switches")


# Copied from experiment/launcher/test/seams.py (DASH, WEATHER): a client
# that sends IPC requests on buttons and a worker that serves "weather".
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


def case_measure():
    h.case("measurements: launcher-open memory and queued IPC (host figures; badge figures deferred)")
    files = dict(FILES)
    files.update({"apps/dash/main.py": DASH, "apps/weather/app.json": b'{"worker": "w.py"}',
                  "apps/weather/w.py": WEATHER})
    volume(files, selection=("dash", "weather"))
    sh = shell()
    dash = z.modules(FG)["main"].OUT
    press(sh, A)
    run(sh, 20)
    press(sh, B)
    run(sh, 20)
    check(len(dash["got"]) == 1 and len([r for r in dash["sent"] if r > 0]) == 5,
          "one round trip, then four slow requests outstanding (%r)" % (dash["sent"],))
    press(sh, HOME)
    m = procman().MEASURE[-1] if procman().MEASURE else {}
    print("measure home: gen=%r queued=%r free=%r alloc=%r ipc=%r" % (
        m.get("gen"), m.get("queued"), m.get("free"), m.get("alloc"), m.get("ipc")))
    check(m.get("free", 0) > 0 and len(m.get("ipc", ())) == 16 and m["ipc"] != (0,) * 16,
          "Home recorded the heap and non-zero IPC counters")
    open_procs(sh)
    press(sh, DOWN)
    press(sh, B)
    run(sh, 50)
    q = z.queued(FG)
    print("measure held client: queued=%d ipc=%r" % (q, tuple(z.stats()["ipc"])))
    check(q >= 1 and ("q%d" % q) in last_shell_text(), "Processes shows the endings queued for the held client (%d)" % q)
    press(sh, UP)
    press(sh, A)
    run(sh, 50)
    gone = [g for g in dash["got"] if g[1] == -5]
    check(len(gone) == 4 and z.queued(FG) == 0, "after resume the client gets PEER_GONE for each request (%r)" % (gone,))


def case_measure_bound():
    h.case("measurements: MEASURE keeps only the last MEASURE_MAX records")
    sh = boot_holder()
    pm = procman()
    del pm.MEASURE[:]
    for i in range(20):
        pm.measure(sh, i)
    check(len(pm.MEASURE) == 16,
          "measure keeps only the last 16 of 20 records, the MEASURE_MAX bound (%d kept)" % len(pm.MEASURE))
    check(pm.MEASURE and pm.MEASURE[0]["gen"] == 4 and pm.MEASURE[-1]["gen"] == 19,
          "measure keeps generations 4 to 19, oldest first (%r newest %r)"
          % (pm.MEASURE[0]["gen"] if pm.MEASURE else None, pm.MEASURE[-1]["gen"] if pm.MEASURE else None))
    check(pm.MEASURE[-1]["phase"] == RUNNING, "measure records the live phase")


def case_notice_redraw():
    h.case("processes: a notice redraws the Processes screen")
    sh = boot_holder("ticker")
    fg = z.occupant(FG)
    open_procs(sh)
    run(sh, 50)
    check(not sh.dirty, "the Processes screen drew and is clean (dirty %r)" % sh.dirty)
    n0 = len(shell_frames())
    check(sh.stop_slot(FG, fg), "the foreground stop was requested")
    check(sh.dirty and len(shell_frames()) == n0,
          "the notice hook only marks the screen dirty")
    run(sh, 50)
    check(len(shell_frames()) > n0,
          "a notice redraws the Processes screen (%d -> %d frames)" % (n0, len(shell_frames())))
    check(sh.mode == "procs" and stops(sh, FG, fg), "the screen stays up after the notice (%r)" % sh.mode)
    h.case("processes: a notice while the launcher is shown leaves it alone")
    press(sh, HOME)
    check(sh.mode == "launcher", "HOME returns to the launcher")
    wk = z.occupant(WK)
    check(sh.stop_slot(WK, wk), "the worker stop was requested")
    run(sh, 50)
    check(sh.mode == "launcher", "a notice while the launcher is shown keeps the launcher (%r)" % sh.mode)


class CountingGC:
    """Stands in for procman's gc module with the costs the badge measured
    (HF13): mem_free() and mem_alloc() 46 ms each, because each walks the
    allocation table of the 8 MB heap. collect() took 6 to 12 ms at the
    REPL; it is charged 140 ms, about the whole hook in session 2, so that a
    collection back in the hook fails the budget on any heap. Every call
    counts and advances the virtual clock."""

    def __init__(self, real):
        self.real = real
        self.calls = []

    def collect(self):
        self.calls.append("collect")
        z._advance(140)

    def mem_free(self):
        self.calls.append("mem_free")
        z._advance(46)
        return self.real.mem_free()

    def mem_alloc(self):
        self.calls.append("mem_alloc")
        z._advance(46)
        return self.real.mem_alloc()


def case_home_no_walk():
    h.case("Home: the hook walks no heap; it records the runtime's last heap sample (HF13)")
    import gc

    sh = boot_holder()
    pm = procman()
    fake = CountingGC(gc)
    real_stats = z.stats
    got = []

    def stats():
        # The runtime's figures, then figures the badge could give with a
        # peak above the last sample, so the record shows which it took.
        st = real_stats()
        got.append(st)
        badge = dict(st)
        badge.update(heap_total=8 << 20, heap_used=3 << 20, heap_peak_used=5 << 20)
        return badge

    n0 = len(sh.logged.lines)
    pm.gc = fake
    z.stats = stats
    try:
        press(sh, HOME)
    finally:
        pm.gc = gc
        z.stats = real_stats
    lines = sh.logged.lines[n0:]
    slow = [s for s in lines if "hook of zeniba_procman took" in s]
    check(sh.mode == "launcher", "HOME opened the launcher (%r)" % sh.mode)
    check(not fake.calls and not slow,
          "the Home hook does not collect or walk the heap (calls %r, %r)" % (fake.calls, slow))
    st = got[-1] if got else {}
    check(len(got) == 1, "the Home press reads stats() once (%d calls)" % len(got))
    check(0 < st.get("heap_used", 0) < st.get("heap_total", 0) and st.get("heap_peak_used", 0) >= st["heap_used"],
          "the fake runtime's stats() gives the last heap sample (%r)" % (st,))
    last = pm.MEASURE[-1] if pm.MEASURE else {}
    check(sorted(last) == ["alloc", "free", "gen", "ipc", "phase", "queued"]
          and last.get("gen") == z.occupant(FG) and last.get("phase") == HELD and last.get("queued") == 0
          and last.get("ipc") == tuple(st.get("ipc", ())) and len(last["ipc"]) == 16
          and last.get("alloc") == 3 << 20 and last.get("free") == 5 << 20,
          "the record keeps gen, phase, queued and ipc, with free and alloc from stats() (%r)" % (last,))
    want = "procman: Home gen=%d queued=%d free=%d alloc=%d" % (
        last.get("gen", -1), last.get("queued", -1), last.get("free", -1), last.get("alloc", -1))
    check(want in lines, "the console line keeps its format (want %r, logged %r)" % (want, lines))
    h.case("Home: without the runtime the record holds no heap figures")
    sh.runtime = False
    try:
        m = pm.measure(sh, 7)
    finally:
        sh.runtime = True
    check(m == {"gen": 7, "phase": 0, "queued": 0, "ipc": (), "free": 0, "alloc": 0},
          "without the runtime free and alloc are 0 (%r)" % (m,))


case_attach()
case_display()
case_stop()
case_notice_redraw()
case_latch()
case_pause_resume()
case_resume_row()
case_switch()
case_measure()
case_measure_bound()
case_home_no_walk()
h.finish("procman")

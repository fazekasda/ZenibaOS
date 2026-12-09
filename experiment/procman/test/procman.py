# SPDX-License-Identifier: Apache-2.0
#
# U02 fixture: the process manager and the Home hook (docs/process-manager.md).
#
#   micropython -X heapsize=96M procman.py <src> <fakes> <volumes test dir>
#
# Prints "procman: ok".
import shellkit
from shellkit import (A, B, BASE, C, DOWN, FG, HELD, HOME, RUNNING, TICKER, UP, WK, board, check,  # noqa: F401
                      h, last_shell_text, press, run, select, shell, stuck, volume, z)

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
        for _ in range(3):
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
    check(ran + queued == 3, "each burst event ran before the hold or waits queued (%d + %d)" % (ran, queued))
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
          and len(last.get("ipc", ())) == 16, "Home recorded memory and the IPC counters (%r)" % (last,))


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
          "queued events first, then EV_RESUMED (%r)" % (evs,))
    check(m.OUT["ticks"] > t0, "its timer runs again")
    check(z.occupant(WK) == w and z.owner(WK) == fg, "the owned worker kept its generation")
    h.case("pause/resume: A on a running foreground does nothing")
    sh.open_screen("procs")
    press(sh, A)
    check(sh.mode == "procs" and "Not held" in last_shell_text(),
          "A on a running foreground keeps the Processes screen (%r)" % (sh.mode,))


case_attach()
case_display()
case_stop()
case_latch()
case_pause_resume()
h.finish("procman")

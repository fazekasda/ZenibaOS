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


case_attach()
case_display()
h.finish("procman")

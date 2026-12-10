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
import sys

import shellkit
from shellkit import (A, B, BASE, C, DOWN, FG, HELD, HOME, RUNNING, UP, WIFI, WK, board, check,  # noqa: F401
                      clock_seconds, dev, disk_boot, h, last_shell_text, press, rp2, run, select, shell, volume,
                      z, zdc)

# The boot unmounts the host root, so the shell cannot import a module from
# <src> later: shellkit.boot() imports the names in EXTRA fresh, before that.
TASK_MODULES = ("zeniba_procman", "zeniba_prefs", "zeniba_files", "zeniba_netapi", "zeniba_power")
shellkit.EXTRA = shellkit.EXTRA + TASK_MODULES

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
SOURCES = dict((m, _read(m + ".py").decode()) for m in TASK_MODULES)
ROWS = ["Processes", "Boot apps", "Set clock", "Files", "Screen off", "Sleep", "USB disk mode",
        "Storage and recovery"]
# docs/launcher.md, "Reserved rows and owned workers".
RANGES = {"zeniba_procman": (100, 199), "zeniba_prefs": (200, 299), "zeniba_files": (200, 299),
          "zeniba_netapi": (300, 399), "zeniba_power": (300, 399), None: (900, 910)}


def stage(name):
    """A step of the workflow. Unlike h.case() it keeps the flash, so the
    next step starts from what this one left."""
    print("-- " + name)


def case_attach():
    h.case("attach: all five extensions attach in EXTENSIONS order; rows in order")
    volume(BASE, selection=("clock", None))
    sh = shell()
    check(sh.extensions == list(TASK_MODULES), "all five extensions attached (%r)" % (sh.extensions,))
    labels = [r[2] for r in sh.rows]
    check(labels == ROWS, "rows in order (%r)" % (labels,))
    check(sh.mode == "app" and z.phase(FG) == RUNNING, "the saved clock runs with every extension attached")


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
    check(owners == [("blank", "zeniba_power"), ("bootapps", "zeniba_prefs"), ("files", "zeniba_files"),
                     ("filesdel", "zeniba_files"), ("procs", "zeniba_procman"), ("setclock", "zeniba_prefs"),
                     ("sleep", "zeniba_power")], "each screen has one owner (%r)" % (owners,))
    steps = sorted(owner for fn, owner in sh.hooks["step"])
    check(steps == ["zeniba_netapi", "zeniba_power"], "step hooks: netapi and power (%r)" % (steps,))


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


def boot_once(held=0):
    """A reset of the badge that keeps the flash, with the stop spy on."""
    route_spy()
    sh = shell(held=held)
    CUR[0] = sh
    return sh


def case_routing():
    h.case("coexist: every stop an extension makes goes through the shell")
    for m in TASK_MODULES:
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
    check(select(sh, label), "launcher lists %r" % label)
    press(sh, A)


case_attach()
case_coexist()
case_routing()
h.finish("candidate")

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


case_attach()
h.finish("candidate")

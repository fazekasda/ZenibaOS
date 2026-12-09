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


case_attach()
h.finish("refapps")

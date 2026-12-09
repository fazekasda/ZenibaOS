# SPDX-License-Identifier: Apache-2.0
#
# U03 fixture: boot selectors, clock setting and file browser
# (docs/settings-files.md).
#
#   micropython -X heapsize=96M setup.py <src> <fakes> <volumes test dir>
#
# Prints "setup: ok".
import os

import shellkit
from shellkit import (A, B, BASE, C, DOWN, FG, HELD, HOME, UP, WK, board, check, clock_seconds, h,  # noqa: F401
                      last_shell_text, press, run, select, shell, volume, z)

# The boot unmounts the host root, so the shell cannot import a module from
# <src> later: shellkit.boot() imports the names in EXTRA fresh, before that.
TASK_MODULES = ("zeniba_prefs", "zeniba_files")
shellkit.EXTRA = shellkit.EXTRA + TASK_MODULES


def case_attach():
    h.case("attach: both modules attach and add rows 200, 210 and 220")
    volume(BASE, selection=("clock", None))
    sh = shell()
    check("zeniba_prefs" in sh.extensions and "zeniba_files" in sh.extensions,
          "both extensions attached (%r)" % (sh.extensions,))
    labels = [r[2] for r in sh.rows]
    check(labels == ["Boot apps", "Set clock", "Files", "USB disk mode", "Storage and recovery"],
          "rows in order (%r)" % (labels,))


case_attach()
h.finish("setup")

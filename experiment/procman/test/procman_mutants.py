# SPDX-License-Identifier: Apache-2.0
"""Mutants for run.py --fixture procman. Same format as
experiment/launcher/test/mutants.py: (label, [(old, new), ...], text a
failing check must contain, file in <src>). Each pattern must occur exactly
once in that file."""

MUTANTS = (
    ("Processes row not registered",
     [("    sh.add_row(ROW_PROCS, \"Processes\", _open, _detail)\n", "    pass\n")],
     "rows in order",
     "zeniba_procman.py"),
    ("owned worker shown as independent",
     [("    if p.owner_gen:\n", "    if False:\n")],
     "Processes shows the worker owned by Holder",
     "zeniba_procman.py"),
)

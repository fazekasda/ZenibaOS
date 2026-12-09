# SPDX-License-Identifier: Apache-2.0
"""Mutants of the U03 modules for run.py --fixture setup. Same format as
experiment/launcher/test/mutants.py; the fourth element names the file in
<src>."""

MUTANTS = (
    ("Files row not registered",
     [("    sh.add_row(ROW_FILES, \"Files\", _open, \"Browse /system.\")\n", "    pass\n")],
     "rows in order",
     "zeniba_files.py"),
)

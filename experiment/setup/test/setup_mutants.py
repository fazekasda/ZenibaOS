# SPDX-License-Identifier: Apache-2.0
"""Mutants of the U03 modules for run.py --fixture setup. Same format as
experiment/launcher/test/mutants.py; the fourth element names the file in
<src>."""

MUTANTS = (
    ("Files row not registered",
     [("    sh.add_row(ROW_FILES, \"Files\", _open, \"Browse /system.\")\n", "    pass\n")],
     "rows in order",
     "zeniba_files.py"),
    ("an invalid time reaches the RTC",
     [("    if not valid_time(t):\n", "    if False:\n")],
     "never reaches rtc_set",
     "zeniba_prefs.py"),
    ("the worker selector is not saved",
     [("            written, self.sel = save_selection(fg, wk)\n",
       "            written, self.sel = save_selection(fg, self.sel[\"worker\"])\n")],
     "the boot log shows the saved pair",
     "zeniba_prefs.py"),
    ("pages taller than the panel",
     [("PAGE = 10\n", "PAGE = 13\n")],
     "inside the 160 x 120 panel",
     "zeniba_files.py"),
    ("delete without stopping the package",
     [("        if not sh.stop_package(pkg_id):\n", "        if False:\n")],
     "both slots are free after the delete",
     "zeniba_files.py"),
)

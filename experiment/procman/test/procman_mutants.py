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
    ("stop bypasses the supervisor",
     [("    ok = sh.stop_slot(slot, gen)\n", "    ok = sh.z.stop(slot, gen) == 0\n")],
     "no error screen",
     "zeniba_procman.py"),
    ("Home not latched",
     [("            self.z.press_home()\n            self.note(\"home_press\")\n",
       "            self.home(self.fg_gen)\n            self.note(\"home_press\")\n")],
     "the home hook runs with the foreground held",
     "zeniba_shell.py"),
    ("resume without the held check",
     [("    if not sh.runtime or sh.z.phase(FG) != PHASE_HELD:\n", "    if not sh.runtime:\n")],
     "A on a running foreground keeps the Processes screen",
     "zeniba_procman.py"),
    # R14 (review finding 1 on PR #22): the measurement must record the
    # foreground's queued count, not the worker's.
    ("R14: measure records the worker's queue count",
     [("        \"queued\": sh.z.queued(FG) if sh.runtime else 0,\n",
       "        \"queued\": sh.z.queued(WORKER) if sh.runtime else 0,\n")],
     "Home recorded the held phase, the two queued events",
     "zeniba_procman.py"),
)

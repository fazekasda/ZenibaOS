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
    # Review findings 2, 3 and note 5 on PR #22.
    ("R3: the measurement bound removed",
     [("    if len(MEASURE) > MEASURE_MAX:\n", "    if False:\n")],
     "MEASURE_MAX bound",
     "zeniba_procman.py"),
    ("R11: a refused stop reports success",
     [("    return (\"Stopped #%d\" if ok else \"#%d did not stop\") % gen, ok\n",
       "    return \"Stopped #%d\" % gen, True\n")],
     "did not stop",
     "zeniba_procman.py"),
    ("R9: the Nothing to stop guard dropped",
     [("    if not gen:\n", "    if False:\n")],
     "Nothing to stop and changes nothing",
     "zeniba_procman.py"),
    ("R10: A on the worker resumes the held foreground",
     [("            self.message = resume_held(sh) if self.sel == FG else \"Select FG to resume\"\n",
       "            self.message = resume_held(sh)\n")],
     "Select FG to resume and keeps it held",
     "zeniba_procman.py"),
    # Note 6 on PR #22: the Processes screen must redraw on notices.
    ("N6: the notice hook not registered",
     [("    sh.on(\"notice\", lambda n: notice(sh, n))\n", "    pass\n")],
     "a notice redraws the Processes screen",
     "zeniba_procman.py"),
    # U02 follow-up notes 2 and 3: the notice hook must only mark the
    # screen dirty, and the measurement must record the live phase.
    ("N2: the notice hook draws immediately",
     [("        sh.dirty = True\n", "        sh.draw()\n")],
     "the notice hook only marks the screen dirty",
     "zeniba_procman.py"),
    ("N3: measure records the held phase",
     [("        \"phase\": sh.z.phase(FG) if sh.runtime else 0,\n",
       "        \"phase\": PHASE_HELD,\n")],
     "measure records the live phase",
     "zeniba_procman.py"),
    # HF13: a gc.collect() in the Home hook cost 139 to 151 ms per press
    # on the badge.
    ("HF13: the Home hook collects garbage",
     [("    m = {\n        \"gen\": gen,\n",
       "    gc.collect()\n    m = {\n        \"gen\": gen,\n")],
     "the Home hook does not collect",
     "zeniba_procman.py"),
)

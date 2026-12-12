# SPDX-License-Identifier: Apache-2.0
"""Mutants for run.py --fixture candidate. Same format as
experiment/launcher/test/mutants.py: (label, [(old, new), ...], text a
failing check must contain, file in <src>). Each pattern must occur exactly
once in that file."""

MUTANTS = (
    ("U04 also claims home",
     [("    sh.on(\"step\", lambda: slow_poll(sh))\n",
       "    sh.on(\"step\", lambda: slow_poll(sh))\n    sh.on(\"home\", lambda gen: False)\n")],
     "all five extensions attached",
     "zeniba_power.py"),
    ("Sleep row outside U04's range",
     [("ROW_SLEEP = 310\n", "ROW_SLEEP = 150\n")],
     "each extension's rows lie in its reserved range",
     "zeniba_power.py"),
    ("the shell accepts a second home claimant",
     [("        if event == \"home\" and self.hooks[\"home\"]:\n", "        if False:\n")],
     "a second home claimant is refused",
     "zeniba_shell.py"),
    ("Processes stops through the supervisor directly",
     [("    ok = sh.stop_slot(slot, gen)\n", "    ok = sh.z.stop(slot, gen) == 0\n")],
     "routed through the shell",
     "zeniba_procman.py"),
    ("Boot apps drops the worker",
     [("            written, self.sel = save_selection(fg, wk)\n",
       "            written, self.sel = save_selection(fg, None)\n")],
     "the pair is saved",
     "zeniba_prefs.py"),
    ("U02 claims Home without opening the launcher",
     [("    measure(sh, gen)\n    return False\n", "    measure(sh, gen)\n    return True\n")],
     "Home opens the launcher with the clock held",
     "zeniba_procman.py"),
    ("deleting a package keeps it as the saved worker",
     [("        clear_selection(pkg_id)\n", "        pass\n")],
     "the saved worker is cleared",
     "zeniba_files.py"),
    ("Files deletes without stopping the package",
     [("        if not sh.stop_package(pkg_id):\n", "        if False:\n")],
     "the running worker was stopped through the shell before the delete",
     "zeniba_files.py"),
    ("Files removes the folder before stopping the package",
     [("        if not sh.stop_package(pkg_id):\n"
       "            return \"An app did not stop; nothing was deleted.\"\n"
       "        remove_tree(APPS + \"/\" + pkg_id)\n",
       "        remove_tree(APPS + \"/\" + pkg_id)\n"
       "        if not sh.stop_package(pkg_id):\n"
       "            return \"An app did not stop; nothing was deleted.\"\n")],
     "the worker slot was already free when the first file was removed",
     "zeniba_files.py"),
    ("a foreground that fails is not reported",
     [("            elif reason != REPLACED:\n", "            elif False:\n")],
     "the broken clock returns to the launcher with the reason",
     "zeniba_shell.py"),
    ("U04 leaves the board's backlight level",
     [("    if sh.display_ok:\n        _light(sh, BACKLIGHT_ON)\n", "")],
     "the candidate shell runs at backlight 128",
     "zeniba_power.py"),
)

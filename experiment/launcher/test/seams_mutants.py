# SPDX-License-Identifier: Apache-2.0
"""Mutants of the U01 shell seams for run.py --fixture seams: each breaks
one safety rule of the extension API in a copy of zeniba_shell.py and must
fail a check of seams.py that mentions its reason. Same format as
mutants.py."""

MUTANTS = (
    ("stop_slot bypasses the supervisor",
     [("            rc = self.z.stop(slot, gen)\n",
       "            self.procs[slot] = None\n            return True\n")],
     "through the supervisor"),
    ("quiesce does not verify the slots are empty",
     [("        ok = free and empty and self.svc is None\n", "        ok = True\n")],
     "quiesce reports a slot that did not stop"),
    ("OWNED_REF left naming another package's worker",
     [("            if not self.owned_ref or not self.owned_ref[1]:\n                return None\n",
       "            return None\n")],
     "another package's worker"),
    ("launcher rows ignore their order",
     [("        self.rows.sort(key=lambda r: (r[0], r[1]))\n", "")],
     "menu order follows order"),
    ("references 1 and 2 left naming the last launches",
     [("                self.z.register_package(ref, self.ref_roots[ref], \"\")\n", "                pass\n")],
     "references 1 and 2 are cleared"),
    ("launch() ignores an open busy_begin() section",
     [("        if self.deleting:\n            self.log(\"launch of %s refused",
       "        if False:\n            self.log(\"launch of %s refused")],
     "refuse while busy_begin() is open"),
    ("OWNED_REF pointed at the new package while a foreground is live",
     [("        late = self.z.occupant(FG) != 0\n", "        late = False\n")],
     "cannot obtain the new package's worker"),
    ("extensions attached before the recovery decisions",
     [("        # An ordinary boot: only now does extension code run.\n        self.attach_extensions()\n", ""),
      ("        self.init_board()\n        if held & GESTURE_MASK:\n",
       "        self.init_board()\n        self.attach_extensions()\n        if held & GESTURE_MASK:\n")],
     "no extension code runs"),
    ("resume() posts no EV_RESUMED",
     [("            self.z.post(FG, self.fg_gen, EV_RESUMED, 0)\n", "            pass\n")],
     "receives EV_RESUMED"),
)

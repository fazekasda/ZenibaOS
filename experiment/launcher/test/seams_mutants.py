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
)

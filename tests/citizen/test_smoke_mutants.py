# SPDX-License-Identifier: Apache-2.0
"""Mutants for run.py --fixture test_smoke.py, in the format of
experiment/launcher/test/mutants.py. Each must make the fixture fail."""

MAIN = "apps/citizen/main.py"
MUTANTS = (
    ("C leaves the game running behind the break",
     [("if screen not in (PLAY, RESULT):", "if screen not in (PLAY, RESULT, BREAK):")],
     "no game is kept on a break", MAIN),
    ("a replaced timer is never cancelled",
     [("            z.cancel(self.timer)\n", "")], "never more than one timer", MAIN),
    ("every finished game is kept",
     [("APP = None\n", "APP = None\nOLD = []\n"),
      ("        self.game = game(level, seed)\n", "        self.game = game(level, seed)\n        OLD.append(self.game)\n")],
     "the heap does not grow", MAIN),
    ("a contact is still open after HOME",
     [("                self.show(BREAK if self.hide else NAME)\n", "                self.show(self.screen)\n")],
     "it comes back on NAME", MAIN),
    ("the break also shows the topic",
     [("            self.cart.quiet(b, self.cfg.name)\n",
       "            self.cart.quiet(b, self.cfg.name)\n            b.text(4, 89, self.cfg.topics[0], 1, AMBER)\n")],
     "shows only ('BREAK',)", MAIN),
    ("the break lets UP open a contact",
     [("if s == BREAK or mask not in (A, B, UP, DOWN):", "if mask not in (A, B, UP, DOWN):"),
      ("        if s == NAME:\n            self.press_name(mask)", "        if s in (NAME, BREAK):\n            self.press_name(mask)")],
     "button 2 shows only ()", MAIN),
)

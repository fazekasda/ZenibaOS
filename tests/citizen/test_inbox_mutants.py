# SPDX-License-Identifier: Apache-2.0
"""Mutants for run.py --fixture test_inbox.py, in the format of
experiment/launcher/test/mutants.py. Each breaks one rule that keeps the
messages from a visitor and must make the fixture fail for that reason."""

MAIN = "apps/citizen/main.py"
INBOX = "apps/citizen/inbox.py"
MUTANTS = (
    ("a note is still there after HOME",
     [("                self.show(BREAK if self.hide else NAME)\n", "                self.show(self.screen)\n")],
     "after HOME no frame has a message", MAIN),
    ("the inbox stays open for ten minutes",
     [("IDLE_MS = 60000  # without a press\n", "IDLE_MS = 600000\n")], "after 60 seconds without a press the card", INBOX),
    ("the count shows on the break",
     [("            self.cart.quiet(b, self.cfg.name)\n",
       "            self.cart.quiet(b, self.cfg.name)\n"
       "            if self.unread:\n                self.cart.envelope(b, self.unread)\n")],
     "the break shows the name alone", MAIN),
    ("one press deletes",
     [("                self.back = NOTE\n                self.show(SURE)\n", "                self.remove()\n")],
     "one press deletes nothing", INBOX),
    ("a locked mailbox leaves the note on the screen",
     [("        elif code == EACCES:\n            self.shut()\n",
       "        elif code == EACCES:\n            self.fresh = True\n")],
     "with a locked mailbox", INBOX),
)

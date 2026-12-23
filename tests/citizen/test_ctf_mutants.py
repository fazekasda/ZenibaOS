# SPDX-License-Identifier: Apache-2.0
"""Mutants for run.py --fixture test_ctf.py, in the format of
experiment/launcher/test/mutants.py. Each breaks one rule that matters to a
player or to privacy and must make the fixture fail for that reason."""

MAIN = "apps/citizen/main.py"
CTF = "apps/citizen/ctf.py"
MUTANTS = (
    ("the address has the nickname",
     [("            self.link = self.url\n", "            self.link = self.url + \".\" + self.nick\n")],
     "the round's code: the code holds", CTF),
    ("a name is taken without the notice",
     [("        elif action == NEW:\n            self.show(NOTICE)\n", "        elif action == NEW:\n            self.names()\n")],
     "before a name is taken", CTF),
    ("the first player answers for both",
     [("value = [\"pick\", self.sid, self.id,", "value = [\"pick\", 1, self.id,")],
     "the answer goes to the player's own session", CTF),
    ("points are claimed that are not saved",
     [("            self.say(\"NO POINTS YET\", \"THE ANSWER IS RIGHT, BUT THE BADGE COULD NOT SAVE IT. SEND IT AGAIN SOON.\",",
       "            self.say(\"SOLVED\", \"THE ANSWER IS RIGHT.\",")],
     "a refused write", CTF),
    ("an answer does not wait for flash",
     [("ANSWER_MS = 15000", "ANSWER_MS = 2000")], "the app asks only what a player may", CTF),
    ("a session outlives its worker",
     [("        self.drop()\n        self.forget()\n        self.token = None\n", "        self.drop()\n        self.token = None\n")],
     "nothing of the old run is kept", CTF),
    ("requests go to the name and not to the token",
     [("ipc.request(self.token,", "ipc.request(\"ctf\",")], "the app asks only what a player may", CTF),
    ("a request is not cancelled",
     [("            ipc.cancel(self.rid)\n", "")], "nobody hears it", CTF),
    ("the invitation stays when admissions close",
     [("        if not r[\"on\"]:\n", "        if not r[\"on\"] and self.screen != QR:\n"),
      ("        if self.screen != QR or r[\"qr\"] != self.link or r[\"line\"] != self.line:\n", "        if self.screen != QR:\n")],
     "admissions close", CTF),
    ("the board does not follow rev",
     [("        elif r[\"rev\"] != self.rev:\n", "        elif self.rev is None:\n")], "an award shows up", CTF),
    ("reading has the idle time of a contact",
     [("IDLE_MS = 180000", "IDLE_MS = 30000")], "three minutes without a button", CTF),
    ("C leaves the CTF running behind the break",
     [("        if screen != VIEW and self.view:\n", "        if screen not in (VIEW, BREAK) and self.view:\n")],
     "no timer, request or view on the break", MAIN),
    ("the CTF is still open after HOME",
     [("                self.show(BREAK if self.hide else NAME)\n", "                self.show(self.screen)\n")],
     "back on the name in one frame", MAIN),
    ("C is lost when memory runs out",
     [("        if mask & C:\n            self.hide = True\n        self.flood", "        self.flood")],
     "a lost button, 4", MAIN),
)

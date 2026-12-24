# SPDX-License-Identifier: Apache-2.0
"""Defects in apps/ctf/main.py that test_controls.py must find, about one for
each safety rule of docs/ctf-controls.md, in the format of
experiment/launcher/test/run.py."""

MAIN = "apps/ctf/main.py"

MUTANTS = tuple([m + (MAIN,) for m in (
    # Stop CTF.
    ("Stop is not on the join screen", [("return s in (HOME, SCORES, JOIN)", "return s in (HOME, SCORES)")], "from join"),
    ("Stop is not in a question", [(' or s == ASK and self.kind == "end"\n', "\n")], "from the question about a session"),
    ("Stop waits for a slow start", [('        if self.doing and self.verb == "start":\n            return True  # the hotspot may be up before the answer comes\n', "")],
     "can be stopped"),
    ("Stop asks nothing", [('            return self.show(ASK, "stop")\n', "            return self.stop()\n")], "B asks about the stop"),
    ("an unread question is answered", [("            if not self.seen:\n                return\n            if k", "            if k")],
     "before the question is shown"),
    ("Stop reports what was not verified", [("e[name] is True", "e is not None")], "radio"),
    ("a worker that still runs has stopped", [("return e is not None and self.gone and", "return e is not None and")], "exit"),
    ("no answer to stop is a success", [("            self.ended = v if status == ipc.OK and not err else None\n",
                                         '            self.ended = v if status == ipc.OK and not err else {"sessions": True, "listeners": True, "radio": True}\n')],
     "a crash verifies nothing"),
    # Phone mode.
    ("a placeholder site is not explained", [('            return self.say(NEEDS_SITE)  # the site is a placeholder\n', '            return self.say("Refused.")\n')],
     "a placeholder says why"),
    # Questions.
    ("the hotspot starts without a question", [('if self.info["mode"] == "hotspot":\n                self.show(ASK, "start")', 'if False:\n                self.show(ASK, "start")')], "the question names it"),
    ("the opening button ends a session", [('yes = A if k == "stop" else UP', 'yes = A if k in ("stop", "end") else UP')], "other buttons end nothing"),
    ("one press resets", [("                if self.presses == 3:\n", "                if self.presses == 1:\n")], "a held button counts once"),
    ("quick presses reset", [("                self.seen = False  # the next one counts once this one is drawn\n", "")],
     "presses that were not made one after another"),
    ("another button does not cancel a reset", [('elif mask == C or k == "reset":', "elif mask == C:")], "another button cancels"),
    ("a question stays open", [("        if self.screen == ASK and past(time.ticks_add(self.shown, CONFIRM_MS)):\n            self.show(HOME)\n", "")],
     "a question that nobody answers goes away"),
    # HOME, the queue, old answers.
    ("a resume keeps the screen", [("            APP.back = True\n", "            APP.fresh = True\n")], "the first screen, asked again"),
    ("events are handled while more wait", [("        if left:\n            return\n        if self.back", "        if self.back")], "no question goes on"),
    ("a full queue is not noticed", [("        if left >= FULL:", "        if False:")], "no press of it counts"),
    ("an old answer is used", [("        if rid == self.rid:\n", "        if True:\n"), ("            ipc.cancel(self.rid)\n", "            pass\n")],
     "case_late"),
    # Secrets.
    ("the key stays behind the question", [("        self.data = self.site = self.rev = None\n", "        self.site = self.rev = None\n        if kind != \"stop\":\n            self.data = None\n")],
     "Stop drops the key"),
    ("the ticket is printed", [("        t = ticket()\n", "        t = ticket()\n        print(t)\n")], "nothing is printed"),
    ("the Wi-Fi code is not escaped", [(r'"\\" + c if c in', "c if c in")], "the codes"),
    # Time and memory.
    ("a save has five seconds", [("FLASH_MS = 15000", "FLASH_MS = 5000")], "has more than 10 seconds"),
    ("no memory ends Controls", [("    if not no_memory(e):\n        raise e\n", "    raise e\n")], "a change that was not made says so"),
    ("busy is not repeated", [("TRIES = 10", "TRIES = 0")], "busy is asked"),
)])

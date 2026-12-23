# SPDX-License-Identifier: Apache-2.0
"""Defects in apps/ctf/web.py and worker.py that test_web.py must find, in the format of
experiment/launcher/test/run.py."""

WEB = "apps/ctf/web.py"
WORKER = "apps/ctf/worker.py"

MUTANTS = tuple([m + (WEB,) for m in (
    ("any host name is served", [("if req.header(\"host\") not in HOSTS or want", "if want")], "reads nothing"),
    ("another site may post", [(" or want == \"POST\" and req.header(\"origin\") != ORIGIN:", ":")], "does not join"),
    ("a cookie outlives its session", [(" and self.sids[i] == self.w.sids[i]:", ":")], "and with it the cookie"),
    ("a round of another session counts", [("        if value.get(\"seed\") != \"%08x\" % seed:\n", "        if False:\n")], "a round of the old session"),
    ("a slow client keeps its place", [("            if item.stage != WAIT or item.late:\n", "            if False:\n")], "a body that does not come"),
    ("a refused request stays open", [("                soon = not self.close(e.value) or soon\n", "                pass\n")], "is closed"),
    ("a full list is not looked through", [("                self.reap()\n", "                pass\n")], "hold no place"),
    ("a close without memory is forgotten", [("                    self.shut[self.shut.index(None)] = req\n", "                    pass\n")], "no memory to close"),
    ("a saved answer that is late is dropped", [("            if item.stage != WAIT or item.late:\n", "            if item.stage != WAIT or item.out is not None:\n")], "is still sent"),
    ("every key is the same", [("LETTERS[b & 31]", "LETTERS[0]")], "every game has a new key"),
    ("a radio that stays up passes for down", [("        if refused or not self.is_down():\n", "        if refused:\n")], "the wearer is told"),
    ("another network passes for the one started", [(" or i[\"epoch\"] != self.epoch:", ":")], "a network that is not the one started"),
)]) + (
    ("another site may leave a message", [("want == \"POST\" and req", "want == \"POST\" and path != MESSAGE and req")],
     "does not leave a message", WEB),
    ("a message is delivered before the store has it",
     [("        self.jobs.append(job)\n        return None\n", "        self.jobs.append(job)\n        return OK\n")],
     "no success before the store has it", WORKER),
    ("the text of a message is logged", [("        return self.w.message(item,", "        print(note)\n        return self.w.message(item,")],
     "nothing printed", WEB),
)

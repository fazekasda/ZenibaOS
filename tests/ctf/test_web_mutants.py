# SPDX-License-Identifier: Apache-2.0
"""Defects in apps/ctf/web.py and worker.py that test_web.py must find, in the format of
experiment/launcher/test/run.py."""

WEB = "apps/ctf/web.py"
WORKER = "apps/ctf/worker.py"
LIVE = "apps/ctf/live.py"

MUTANTS = tuple([m + (WEB,) for m in (
    ("any host name is served", [("if req.header(\"host\") not in HOSTS or want", "if want")], "reads nothing"),
    ("another site may post", [(" or want == \"POST\" and req.header(\"origin\") != ORIGIN:", ":")], "does not join"),
    ("a cookie outlives its session", [(" and self.sids[i] == self.w.sids[i]:", ":")], "and with it the cookie"),
    ("a round of another session counts", [("        if value.get(\"seed\") != \"%08x\" % seed:\n", "        if False:\n")], "a round of the old session"),
    ("a slow client keeps its place", [("            if item.stage != WAIT or item.late:\n", "            if False:\n")], "a body that does not come"),
    ("a refused request stays open", [("                self.close(e.value)\n", "                pass\n")], "is closed"),
    ("a full list is not looked through", [("                self.reap()\n", "                pass\n")], "hold no place"),
    ("a saved answer that is late is dropped", [("            if item.stage != WAIT or item.late:\n", "            if item.stage != WAIT or item.out is not None:\n")], "is still sent"),
    ("every key is the same", [("LETTERS[b & 31]", "LETTERS[0]")], "every game has a new key"),
    ("a network that is coming up is started again", [("            if znet.info()[\"mode\"] != znet.MODE_HOTSPOT:\n", "            if True:\n")], "it is not started again"),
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
    # The live rounds.
    ("AGAIN has no limit", [("        if len(times) >= AGAIN_MAX:\n", "        if False:\n")], "10 parts a second", LIVE),
    ("a stream follows a stream at once", [("not 0 <= time.ticks_diff(now, s.done) < QUIET_MS", "True")], "none within 1 s", LIVE),
    ("a second stream during one", [("            if s is None or s.datagrams is None and not 0", "            if True or not 0")],
     "one stream of 14", LIVE),
    ("the secret is logged", [("            r = made[1][id] = RULES[id].Round(seed, made[0])\n",
                               "            r = made[1][id] = RULES[id].Round(seed, made[0])\n"
                               "            print(\"\".join([\"%02x\" % b for b in made[0]]))\n")],
     "a secret is in nothing", LIVE),
    ("the secret is sent", [("                    return text\n",
                             "                    return text + \"\".join([\"%02x\" % b for b in secret])\n")],
     "a secret is in nothing", LIVE),
    ("a stop leaves the ports to the radio", [("                self.ends[i].close()\n", "")], "Stop closes the ports", LIVE),
    ("a callback takes every datagram", [("self.web.live.budget = live.EACH", "self.web.live.budget = 99")], "at most 4 in one",
     WORKER),
    ("a seed of no session is served", [("        sid = self.w.game.find(\"relay\", said[1])\n",
                                         "        sid = self.w.game.find(\"relay\", said[1]) or 1\n")],
     "no reply to a seed of no session", LIVE),
    ("a HEAD is dropped before it is out", [("            item.req.write(b\"\")\n            return False\n",
                                             "            return True\n")], "then the head is out", WEB),
    ("EIO from a port ends the start", [("if self.phase == 5 and e.args[0] == EIO or", "if False or")], "it starts", WEB),
    ("any error of a port is tried again", [("self.phase == 5 and e.args[0] == EIO or", "self.phase == 5 or")], "tries", WEB),
    ("a round outlives its session", [("        self.made.pop(sid, None)\n        self.streams", "        self.streams")],
     "and its rounds with it", LIVE),
)

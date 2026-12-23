# SPDX-License-Identifier: Apache-2.0
"""Defects in apps/ctf/web.py that test_web.py must find, in the format of
experiment/launcher/test/run.py."""

WEB = "apps/ctf/web.py"

MUTANTS = tuple([m + (WEB,) for m in (
    ("any host name is served", [("if req.header(\"host\") not in HOSTS or want", "if want")], "reads nothing"),
    ("another site may post", [(" or want == \"POST\" and req.header(\"origin\") != ORIGIN:", ":")], "does not join"),
    ("a cookie outlives its session", [(" and self.sids[i] == self.w.sids[i]:", ":")], "and with it the cookie"),
    ("a round of another session counts", [("        if value.get(\"seed\") != \"%08x\" % seed:\n", "        if False:\n")], "a round of the old session"),
    ("a slow client keeps its place", [("        if late and not saving:\n", "        if False:\n")], "a body that does not come"),
    ("every key is the same", [("LETTERS[b & 31]", "LETTERS[0]")], "every game has a new key"),
    ("a radio that stays up passes for down", [("        if refused or not self.is_down():\n", "        if refused:\n")], "the wearer is told"),
    ("another network passes for the one started", [(" or i[\"epoch\"] != self.epoch:", ":")], "a network that is not the one started"),
)])

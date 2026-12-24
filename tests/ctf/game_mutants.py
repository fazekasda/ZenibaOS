# SPDX-License-Identifier: Apache-2.0
"""Planted defects for test_game.py.

  python3 tests/ctf/game_mutants.py <Python or MicroPython> ...

Each mutant removes one safeguard from a copy of apps/ctf/game.py, and the
named test must then fail on every interpreter given. A pattern that is not
found exactly once is an error, so a refactor cannot silently retire a mutant."""
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(HERE, "..", "..", "apps", "ctf")
WAITING = "        p.waiting = tuple([i for i in p.waiting if i != id])\n"

MUTANTS = (
    ("a nickname of 17 characters", [("NICK_MAX = 16", "NICK_MAX = 17")], "test_join"),
    ("a control character in a nickname", [('" " <= c <= "~"', 'c <= "~"')], "test_join"),
    ("tabs are trimmed too", [('nick.strip(" ")', "nick.strip()")], "test_join"),
    ("one player in two sessions", [("        if p and p.live:\n", "        if False:\n")], "test_taken_and_full"),
    ("nicknames differ in case", [("self._players.get(nick.lower())\n        if p and", "self._players.get(nick)\n        if p and"),
                                  ("        key = nick.lower()\n        if key", "        key = nick\n        if key")],
     "test_taken_and_full"),
    ("a third session", [("len(self._sessions) >= self._slots", "len(self._sessions) > self._slots")], "test_taken_and_full"),
    ("always two slots", [("self._slots = settings.maxPlayers", "self._slots = 2")], "test_taken_and_full"),
    ("a full badge hides that a nickname is taken",
     [('        if p and p.live:\n            return "taken"\n', ""),
      ('            return "full"\n', '            return "full"\n        if p and p.live:\n            return "taken"\n')],
     "test_taken_and_full"),
    ("a session ID is used again", [("        sid = self._sid + 1\n", "        sid = len(self._sessions) + 1\n")],
     "test_session_ids_are_never_reused"),
    ("ending a session frees no nickname", [("        s.player.live = False\n", "")], "test_stale_sessions"),
    ("an ended session goes on", [("        del self._sessions[sid]\n", "        self._slots += 1\n")], "test_stale_sessions"),
    ("True is session 1", [("self._sessions.get(sid) if type(sid) is int else None",
                            "self._sessions.get(sid) if isinstance(sid, (int, float)) else None")], "test_stale_sessions"),
    ("points end with the session", [("        s.player.live = False\n", "        s.player.live = False\n"
                                      "        self._players.pop(s.player.name.lower())\n")], "test_points_come_back"),
    ("the last spelling wins", [("        p.live = True\n", "        p.live = True\n        p.name = nick\n")],
     "test_the_first_spelling_is_kept"),
    ("nicknames are never forgotten", [("            self._forget()\n", "")], "test_idle_nicknames_are_bounded"),
    ("eight nicknames are remembered", [("IDLE_MAX = 16", "IDLE_MAX = 8")], "test_what_is_forgotten"),
    ("one nickname is forgotten at a time", [("            for key in idle:\n", "            for key in idle[:1]:\n")],
     "test_what_is_forgotten"),
    ("a join that is refused forgets nicknames",
     [("        if len(self._sessions) >= self._slots:\n", "        self._forget()\n        if len(self._sessions) >= self._slots:\n")],
     "test_what_is_forgotten"),
    ("a join that is refused with taken forgets nicknames",
     [("            return \"taken\"\n", "            self._forget()\n            return \"taken\"\n")], "test_what_is_forgotten"),
    ("a join that is refused with nick forgets nicknames",
     [("        if nick is None:\n            return \"nick\"\n", "        if nick is None:\n            self._forget()\n            return \"nick\"\n")],
     "test_what_is_forgotten"),
    ("a waiting award is forgotten", [("p.done or p.waiting)]", "p.done)]")], "test_idle_nicknames_are_bounded"),
    ("a session's player is forgotten", [("not (p.live or p.done", "not (p.done")], "test_idle_nicknames_are_bounded"),
    ("a new seed on every call", [("        if id not in s.seeds:\n", "        if True:\n")], "test_seeds"),
    ("two sessions draw one seed", [("                seed = (seed + 1) & M32\n", "                pass\n")],
     "test_two_sessions_never_share_a_seed"),
    ("a seed of 33 bits", [("(seed + 1) & M32", "seed + 1")], "test_two_sessions_never_share_a_seed"),
    ("a seed of any size", [("self._rand() & M32", "self._rand()")], "test_seeds"),
    ("a code with more after it", [("return value == code if", "return value[:6] == code if")], "test_almost_right"),
    ("a code with spaces around it", [("return value == code if", "return value.strip() == code if")], "test_almost_right"),
    ("a code in lower case", [("return value == code if", "return value.upper() == code if")], "test_almost_right"),
    ("the start of an answer", [("list(value) == answer", "list(value) == answer[:len(value) or 9]")], "test_almost_right"),
    ("an answer with more after it", [("list(value) == answer", "list(value)[:len(answer)] == answer")],
     "test_almost_right"),
    ("an answer with more before it", [("list(value) == answer", "list(value)[-len(answer):] == answer")],
     "test_almost_right"),
    ("a code counts for any session", [("        seed = self._seed(s, id)\n        if kind", "        seed = self._seed("
                                        "list(self._sessions.values())[0], id)\n        if kind")], "test_mix_ups"),
    ("a live result needs no seed", [("            return value == seed\n", "            return True\n")], "test_mix_ups"),
    ("rounds are cached for all sessions", [("        self.right = {}", "        self.right = RIGHT"),
                                            ("\nclass Session:", "\nRIGHT = {}\n\n\nclass Session:")], "test_mix_ups"),
    ("every submission makes the round again", [("        if id not in s.facts:\n", "        if True:\n"),
                                               ("        if id not in s.right:\n", "        if True:\n")],
     "test_rounds_are_made_once"),
    ("True counts as 1", [("if type(n) is not int]", "if type(n) not in (int, bool)]")], "test_malformed_input"),
    ("a live result of any type", [(' and type(value) is int\n', "\n")], "test_malformed_input"),
    ("a phone round takes a live result", [("    if id not in rounds.PHONE:\n        return",
                                            '    if id not in rounds.PHONE or kind == "solved":\n        return')],
     "test_malformed_input"),
    ("a kind that equals everything", [("    if type(kind) is not str:\n        return False\n", "")], "test_malformed_input"),
    ("off is said before sid", [('        if not s:\n            return "err", "sid"\n        if not self._on(id):\n'
                                 '            return "err", "off"\n',
                                 '        if not self._on(id):\n            return "err", "off"\n        if not s:\n'
                                 '            return "err", "sid"\n')], "test_order_of_errors"),
    ("done is said before args", [('        if not well_formed(id, kind, value):\n            return "err", "args"\n'
                                   "        p = s.player\n", "        p = s.player\n"),
                                  ('            return ("done",)\n', '            return ("done",)\n'
                                   '        if not well_formed(id, kind, value):\n            return "err", "args"\n')],
     "test_order_of_errors"),
    ("a player is live before the session is made",
     [("        sid = self._sid + 1\n        reply", "        p.live = True\n        sid = self._sid + 1\n        reply"),
      ("        self._sid = sid\n        p.live = True\n", "        self._sid = sid\n")], "test_a_call_that_failed"),
    ("an award waits before the reply is made",
     [('        reply = "award", p.name, id\n        p.waiting += (id,)\n        return reply\n',
       '        p.waiting += (id,)\n        return "award", p.name, id\n')], "test_a_call_that_failed"),
    ("an award is done before its points are known",
     [("        points = self._points[id]\n        waiting", "        waiting"),
      ("            p.points += points\n", "            p.points += self._points[id]\n")], "test_a_call_that_failed"),
    ("a challenge that is off", [("type(id) is str and id in self._points and (", "type(id) is str and (")], "test_off"),
    ("a live round without the hotspot", [(" and (self._hotspot or id in rounds.PHONE)", "")], "test_off"),
    ("a solved challenge gives an award again", [('            return ("done",)\n', "            pass\n")], "test_repeats"),
    ("points for every commit", [("        if id not in p.done:\n", "        if True:\n")], "test_repeats"),
    ("points before the commit", [("        p.waiting += (id,)\n", "        self._add(p, id)\n")],
     "test_an_award_counts_once_committed"),
    ("a waiting award is given out again", [('            return "err", "busy"\n', "            pass\n")],
     "test_an_award_counts_once_committed"),
    ("a new session drops a waiting award", [("        p.live = True\n", "        p.live = True\n        p.waiting = ()\n")],
     "test_an_award_counts_once_committed"),
    ("a waiting award blocks every challenge", [("        if id in p.waiting:\n", "        if p.waiting:\n")],
     "test_an_award_counts_once_committed"),
    ("a late award without a session is lost", [("            self._add(self._player(nick), id)\n",
                                                 "            if self._player(nick).live:\n"
                                                 "                self._add(self._player(nick), id)\n")],
     "test_a_late_award_counts_without_a_session"),
    ("a failed award keeps waiting", [("        if p:\n    " + WAITING, "")], "test_a_failed_award"),
    ("one failure frees every award", [("        if p:\n    " + WAITING, "        if p:\n            p.waiting = ()\n")],
     "test_a_failed_award"),
    ("a failure takes a point back", [("        if p:\n    " + WAITING, "        if p:\n    " + WAITING
                                       + "            p.done = tuple([i for i in p.done if i != id])\n")], "test_every_order"),
    ("reload leaves a waiting award alone", [("            for id in ids:\n                self._add(p, id)\n",
                                              "            for id in ids:\n                if id not in p.waiting:\n"
                                              "                    self._add(p, id)\n")], "test_an_uncertain_award"),
    ("reload frees what it does not find", [('        for nick, ids in season["players"]:\n',
                                             "        for p in self._players.values():\n            p.waiting = ()\n"
                                             '        for nick, ids in season["players"]:\n')], "test_an_uncertain_award"),
    ("an older reading takes points back", [('        for nick, ids in season["players"]:\n',
                                             "        for p in self._players.values():\n            p.done, p.points = (), 0\n"
                                             "        self._ranking = None\n"
                                             '        for nick, ids in season["players"]:\n')], "test_an_uncertain_award"),
    ("a full store counts as wrong", [("        p.waiting += (id,)\n", "        p.waiting += (id,)\n"
                                       "        p.wrong[id] = (wrong + 1, now_ms)\n")], "test_a_full_store"),
    ("other rules are accepted", [('            raise ValueError("season")\n', "            pass\n")], "test_frozen_rules"),
    ("only the selected challenges are compared", [('season["rules"] != self._rules', '[r[0] for r in season["rules"]] != '
                                                    "[r[0] for r in self._rules]")], "test_frozen_rules"),
    ("four wrong submissions", [("WRONG_MAX = 3", "WRONG_MAX = 4")], "test_three_wrong_submissions"),
    ("the wait is a millisecond short", [("gone < WAIT_MS", "gone < WAIT_MS - 1")], "test_three_wrong_submissions"),
    ("a submission starts the wait again", [('                return "wait", WAIT_MS - gone\n',
                                             "                p.wrong[id] = (wrong, now_ms)\n"
                                             '                return "wait", WAIT_MS - gone\n')], "test_three_wrong_submissions"),
    ("one submission after the wait", [("            wrong = 0\n", "            wrong = 2\n")], "test_three_wrong_submissions"),
    ("the wait is for every challenge", [("p.wrong.get(id, (0, 0))", "p.wrong.get(0, (0, 0))"),
                                         ("p.wrong[id] = (wrong", "p.wrong[0] = (wrong")], "test_three_wrong_submissions"),
    ("the clock never wraps", [("(now_ms - since) & TICKS", "now_ms - since")], "test_the_wait_over_a_wrap_of_the_clock"),
    ("the wrap is 32 bits", [("TICKS = 0x3FFFFFFF", "TICKS = 0xFFFFFFFF")], "test_the_wait_over_a_wrap_of_the_clock"),
    ("joining again ends the wait", [("        p.live = True\n", "        p.live = True\n        p.wrong = {}\n")],
     "test_joining_again_does_not_end_the_wait"),
    ("ranks without gaps", [("else n + 1\n", "else (rows[-1][0] if rows else 0) + 1\n")], "test_ranks_with_ties"),
    ("no shared ranks", [("rank = rows[-1][0] if rows and rows[-1][2] == -minus else n + 1", "rank = n + 1")],
     "test_ranks_with_ties"),
    ("ties in ASCII order", [("(-p.points, key, p.name)", "(-p.points, p.name, p.name)")], "test_ranks_with_ties"),
    ("lowest first", [("(-p.points, key, p.name)", "(p.points, key, p.name)"),
                      ("rows[-1][2] == -minus", "rows[-1][2] == minus"),
                      ("(rank, name, -minus)", "(rank, name, minus)")], "test_ranks_with_ties"),
    ("players without an award are ranked", [(" for key, p in self._players.items() if p.done])",
                                              " for key, p in self._players.items()])")], "test_ranks_with_ties"),
    ("an old board after an award", [("            self._ranking = None\n", "")], "test_ranks_with_ties"),
    ("a negative offset counts from the end", [("offset < 0 or ", "")], "test_board_bounds"),
    ("the caller can change the board", [("(rank, name, -minus)", "[rank, name, -minus]"),
                                         ("[list(row) for row in ", "[row for row in ")], "test_board_bounds"),
    ("the board is sorted for every page", [("        if self._ranking is None:\n", "        if True:\n")], "test_memory"),
)


def run(source, tmp, interpreter, number):
    label, edits, must = MUTANTS[number]
    for old, new in edits:
        if source.count(old) != 1:
            return "pattern found %d times: %r" % (source.count(old), old)
        source = source.replace(old, new)
    app = os.path.join(tmp, "%d-%s" % (number, os.path.basename(interpreter)))
    os.mkdir(app)
    for name in ("rounds.py", "settings.py"):
        shutil.copy(os.path.join(APP, name), app)
    with open(os.path.join(app, "game.py"), "w") as f:
        f.write(source)
    heap = ["-X", "heapsize=32M"] if "micropython" in os.path.basename(interpreter) else ["-B"]
    p = subprocess.run([interpreter] + heap + [os.path.join(HERE, "test_game.py"), app, must],
                       capture_output=True, text=True, timeout=600)
    lines = (p.stdout + p.stderr).splitlines()
    if p.returncode != 1 or "FAIL " + must not in lines:
        return "not caught by " + must + "\n" + "\n".join(lines[-40:])
    return None


def main(interpreters):
    with open(os.path.join(APP, "game.py")) as f:
        source = f.read()
    # Only MicroPython can measure memory.
    jobs = [(i, n) for i in interpreters for n in range(len(MUTANTS))
            if MUTANTS[n][2] != "test_memory" or "micropython" in os.path.basename(i)]
    workers = int(os.environ.get("NIX_BUILD_CORES") or 0) or os.cpu_count()
    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(lambda job: run(source, tmp, *job), jobs))
    caught = 0
    for (interpreter, n), problem in zip(jobs, results):
        caught += problem is None
        print("%s  %s: %s" % ("ok  " if problem is None else "FAIL", os.path.basename(interpreter), MUTANTS[n][0]))
        if problem:
            print(problem)
    print("mutants: %d caught of %d" % (caught, len(jobs)))
    return 0 if caught == len(jobs) and jobs else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

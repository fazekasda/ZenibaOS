# SPDX-License-Identifier: Apache-2.0
#
# CTF05 fixture: memory that runs out at every allocation of an award, a
# season reset and a settings save, from the worker's call to its result
# (docs/ctf-store.md, "Tests"). Runs on the port of nomem-port.patch.
#
#   micropython -X heapsize=96M memory.py <src> <fakes> <volumes test dir>
#
# Prints "memory: ok".
from ctfkit import ADA, BOB, ONE, RULES, TWO, h, players
from memkit import sweep


def two(b):
    b("award", "s1", RULES, "ada", "lease")
    b("award", "s2", RULES, "ada", "lease")


sweep("first award", lambda b: None, lambda st: st.award("s1", RULES, "ada", "lease"), players, [], [ADA])
sweep("second player", two, lambda st: st.award("s1", RULES, "bob", "lease"), players, [ADA], [ADA, BOB])
sweep("season reset", two, lambda st: st.reset_season("s1"), players, [ADA], [])
token = [None]


def saved(b):
    r = b("settings")
    token[0] = r[1]
    return r[0]


def one(b):
    b("save_settings", ONE, "none")
    saved(b)


sweep("settings save", one, lambda st: st.save_settings(TWO, token[0]), saved, ONE, TWO)

h.finish("memory")

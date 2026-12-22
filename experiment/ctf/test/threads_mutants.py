# SPDX-License-Identifier: Apache-2.0
#
# Defects that threads.py must catch: the order in which the two cores write
# and read a request (experiment/launcher/test/run.py describes the format).
# The interleavings find them without depending on time.
P = "zeniba_ctfstore.py"
MUTANTS = (
    ("a request is published before its arguments",
     [("                q[2], q[3] = fn, args\n                q[0] = self._n  #",
       "                q[0] = self._n\n                q[2], q[3] = fn, args  #")],
     "each request ran once", P),
    ("a result is published before its value",
     [("            a[1], a[2] = _run(sh, q[2], q[3])\n            a[0] = n  #",
       "            r = _run(sh, q[2], q[3])\n            a[0] = n\n            a[1], a[2] = r  #")],
     "each request ran once", P),
    ("a pair is free before its result is read",
     [("                value, error = a[1], a[2]\n                q[2] = q[3] = None\n                q[1] = n  #",
       "                q[1] = n\n                value, error = a[1], a[2]  #")],
     "each request ran once", P),
    ("core 0 runs the lowest number it sees",
     [("    n = store._ran + 1\n    for q, a in zip(store._ask, store._ans):\n",
       "    n = min([q[0] for q, a in zip(store._ask, store._ans) if q[0] != a[0]] or [-1])\n"
       "    for q, a in zip(store._ask, store._ans):\n")],
     "each request ran once", P),
    ("an event that is due does not hold up the next request",
     [("store._due) == FULL:\n        return\n    store._due = 0\n", "store._due) != FULL:\n        store._due = 0\n")],
     "each request ran once", P),
)

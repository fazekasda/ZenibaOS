# SPDX-License-Identifier: Apache-2.0
#
# Defects that handover.py must catch (experiment/launcher/test/run.py
# describes the format).
P = "zeniba_ctfstore.py"
MUTANTS = (
    ("any package gets the objects", [(" or (p.pkg_id or \"\").lower() != PACKAGE or \\\n", " or \\\n")],
     "another package gets no module", P),
    ("the package is judged by its name",
     [("(p.pkg_id or \"\").lower() != PACKAGE", "(p.pkg_id or \"\").lower() != PACKAGE and p.label != PACKAGE")],
     "a package that is only called ctf gets nothing", P),
    ("the hand-over event is not repeated",
     [("            if sh.z.post(slot, gen, EV_STORE, 0) == FULL:\n                continue  # again on the next step\n",
       "            sh.z.post(slot, gen, EV_STORE, 0)\n")],
     "refused events come later", P),
    ("handed over on every step", [("        if st[0] != gen:\n", "        if True:\n")], "once per instance", P),
    ("a ticket outlives its instance", [("            if slot == FG:\n                _ticket[0] = None\n", "")],
     "the ticket ends with its instance", P),
    ("the ticket ends only with the next step", [("    sh.on(\"notice\", lambda n: expire(sh))\n", "")],
     "the ticket ends with its instance", P),
    ("a worker's end clears the ticket",
     [("            if slot == FG:\n                _ticket[0] = None\n", "            _ticket[0] = None\n")],
     "the ticket outlives a worker", P),
    ("every instance has the same ticket", [("binascii.hexlify(os.urandom(4)).decode()", "\"0a1b2c3d\"")],
     "a new instance gets a new ticket", P),
    ("any ticket is accepted", [("t is not None and type(ticket) is str and ticket == t", "t is not None")],
     "and nothing else", P),
    ("the ticket is logged", [("GUEST[slot], gen)\n", "GUEST[slot] + str(_ticket), gen)\n")],
     "the ticket is not logged", P),
    ("a new worker gets the old store", [("                st[2] = Store()\n", "                st[2] = _old[0]\n"),
                                         ("_ticket = [None]  #", "_old = [Store()]\n_ticket = [None]  #")],
     "a new worker gets its own store", P),
    ("a stopped worker's requests run", [("        if not gen:\n            continue\n",
                                          "        if not gen:\n            if slot == WORKER and _was[0]:\n"
                                          "                serve(sh, 0, _was[0])\n            continue\n"),
                                         ("                st[2] = Store()\n", "                st[2] = _was[0] = Store()\n"),
                                         ("_ticket = [None]  #", "_was = [None]\n_ticket = [None]  #")],
     "nor do later steps", P),
)

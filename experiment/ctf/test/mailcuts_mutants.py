# SPDX-License-Identifier: Apache-2.0
#
# Defects that mailcuts.py must catch: an order of writes or a check that
# keeps the mailbox whole (experiment/launcher/test/run.py describes the
# format).
P, Q = "zeniba_ctfstore.py", "zeniba_mailbox.py"
MUTANTS = (
    ("the index is written before the message",
     [("    _write(mail_file(mid), body)\n    box[MSGS]", "    box[MSGS]"),
      ("    box[MIDS] = mid + 1\n    put_mailbox(box)\n", "    box[MIDS] = mid + 1\n    put_mailbox(box)\n    _write(mail_file(mid), body)\n")],
     "an append, cut", P),
    ("the index is written in place", [("    _write(tmp, _crc(body) + body)\n", "    _write(path, _crc(body) + body)\n    _write(tmp, _crc(body) + body)\n")],
     "the first append, cut", P),
    ("the index is removed before it is replaced", [("    os.rename(tmp, path)\n", "    _remove(path)\n    os.rename(tmp, path)\n")],
     "a mark, cut", P),
    ("a message is deleted before its entry", [("    cs.put_mailbox(box)  # from here on its other messages do not exist\n    cs.sweep(box)\n",
                                                "    cs.sweep(box)\n    cs.put_mailbox(box)\n")], "a deletion, cut", Q),
    ("an append is acknowledged before it is stored",
     [("    _commit(_append, box,", "    try:\n        _commit(_append, box,"),
      ("bool(note) + 2 * bool(contact), sub)\n", "bool(note) + 2 * bool(contact), sub)\n    except OSError:\n        pass\n")],
     "an append, cut", P),
    ("the first append makes no index first", [("    if box[MIDS] == 1:\n        put_mailbox(box)  # an index from here on, see mailbox()\n", "")],
     "the first append, cut", P),
    ("a new PIN deletes first", [("    salt = binascii", "    box[cs.PIN] = None\n    cs._commit(cs.put_mailbox, box)\n    salt = binascii")],
     "a PIN change, cut", Q),
    ("a reset takes two commits", [("    cs._commit(_shrink, box)\n\n\n# ---- messages", "    pin, box[cs.PIN] = [\"a\", \"b\", 0], None\n"
                                    "    cs._commit(cs.put_mailbox, mailbox_without_pin())\n    cs._commit(_shrink, box)\n\n\n"
                                    "def mailbox_without_pin():\n    box = cs.mailbox()\n    box[cs.PIN] = None\n    return box\n\n\n# ---- messages")],
     "a reset, cut", Q),
    ("a wrong PIN is told before it is counted",
     [("    cs._commit(_count, box, right)\n    return", "    try:\n        cs._commit(_count, box, right)\n    except OSError:\n        pass\n    return")],
     "a wrong PIN is only told once it is counted", Q),
    ("the first lookup counts", [("            with _open(path) as f:\n", "            with open(path, \"rb\") as f:\n")],
     "a failed read before or in", P),
    ("free space is not checked", [("    _space(\"/\", MAIL_SPACE)\n", "")], "refuses the next one whole", P),
    ("an append asks for one free block", [("MAIL_SPACE = 8", "MAIL_SPACE = 1")], "refuses the next one whole", P),
)

# The line that ends a mutant's run at its first right failure (ctfkit.py).
_TOP = "# SPDX-License-Identifier: Apache-2.0\n"
MUTANTS = tuple((m[0], m[1] + [(_TOP, _TOP + "# must: " + m[2] + "\n")]) + m[2:] for m in MUTANTS)

# SPDX-License-Identifier: Apache-2.0
#
# Defects that mailmem.py must catch: what one failed allocation can do to
# the mailbox (experiment/launcher/test/run.py describes the format).
P, Q = "zeniba_ctfstore.py", "zeniba_mailbox.py"
MUTANTS = (
    ("a read without memory counts as no mailbox",
     [("                return f.read(min(size, limit) + 1)\n        except OSError as e:\n",
       "                return f.read(min(size, limit) + 1)\n        except MemoryError:\n            return None\n        except OSError as e:\n"),
      ("        if _names(MAIL_DIR, MAIL_PREFIX):\n            raise OSError(EIO)\n", "")],
     "the fourth message, allocation n:", P),
    ("a failed write without memory is no EIO", [("    except Exception as e:  # noqa: BLE001\n        e = OSError(EIO, getattr(e, \"errno\", None))\n",
                                                  "    except OSError as e:\n        e = OSError(EIO, getattr(e, \"errno\", None))\n")],
     "a deletion, allocation n:", P),
    ("the attempt and its end are two commits", [("    cs._commit(_count, box, right)\n",
                                                  "    cs._commit(_count, box, False)\n    if right:\n        rec[2] = 0\n        cs._commit(cs.put_mailbox, box)\n")],
     "a right PIN, allocation n", Q),
    ("the count is made after the write", [("    for m in box[MSGS]:\n        n += m[1]\n    _unread[0] = None\n", "    _unread[0] = None\n"),
                                           ("    _unread[0] = n\n", "    _unread[0] = len([1 for m in box[MSGS] if m[1]])\n"),
                                           ("    _put(MAIL_DIR, MAIL_TMP, MAIL_INDEX, box)\n", "    _unread[0] = 0\n    _put(MAIL_DIR, MAIL_TMP, MAIL_INDEX, box)\n")],
     "allocation n", P),
)

# The line that ends a mutant's run at its first right failure (ctfkit.py).
_TOP = "# SPDX-License-Identifier: Apache-2.0\n"
MUTANTS = tuple((m[0], m[1] + [(_TOP, _TOP + "# must: " + m[2] + "\n")]) + m[2:] for m in MUTANTS)

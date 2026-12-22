# SPDX-License-Identifier: Apache-2.0
#
# Defects that nomem.py must catch: an error of a request that is lost or
# becomes another one without memory (experiment/launcher/test/run.py
# describes the format).
P = "zeniba_ctfstore.py"
MUTANTS = (
    ("an exception without its errno ends the request",
     [("                if error and not error.args:\n                    raise MemoryError  # the pair is still taken\n", "")],
     "later-EIO: result() without memory", P),
    ("award()'s exception is in the queue",
     [("        return OTHER_RULES\n", "        raise ValueError(OTHER_RULES)\n"),
      ("            except OSError as e:\n                failed = e\n                if e.errno in REFUSED:\n",
       "            except ValueError as e:\n                a[1], a[2] = e, 0\n"
       "            except OSError as e:\n                failed = e\n                if e.errno in REFUSED:\n"),
      ("                elif value is OTHER_RULES:\n                    error = ValueError(value)\n",
       "                elif isinstance(value, Exception):\n                    error = value\n")],
     "other rules (full)", P),
    ("an error without errno is passed on",
     [("                if e.errno in REFUSED:\n", "                if e.errno is None or e.errno in REFUSED:\n")],
     "full-EIO: result() without memory", P),
)

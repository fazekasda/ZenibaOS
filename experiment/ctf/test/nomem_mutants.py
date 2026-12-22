# SPDX-License-Identifier: Apache-2.0
#
# Defects that nomem.py must catch: an error of a request that is lost or
# becomes another one without memory (experiment/launcher/test/run.py
# describes the format).
P = "zeniba_ctfstore.py"
MUTANTS = (
    ("an exception without its errno ends the request",
     [("                if error and not _sound(error):\n                    raise NO_MEMORY  # the pair is still taken\n", "")],
     "later-EIO: result() without memory", P),
    ("award()'s exception is in the queue",
     [("        return OTHER_RULES\n", "        raise ValueError(OTHER_RULES)\n"),
      ("            except OSError as e:\n                failed = e\n                if _errno(e) in REFUSED:\n",
       "            except ValueError as e:\n                a[1], a[2] = e, 0\n"
       "            except OSError as e:\n                failed = e\n                if _errno(e) in REFUSED:\n"),
      ("                elif value is OTHER_RULES:\n                    error = ValueError(value)\n",
       "                elif isinstance(value, Exception):\n                    error = value\n")],
     "other rules (full)", P),
    ("an error without errno is passed on",
     [("                if _errno(e) in REFUSED:\n", "                if e.errno is None or e.errno in REFUSED:\n")],
     "full-EIO: result() without memory", P),
    ("the static object's errno is believed", [("    return None if e is SHARED else e.errno\n", "    return e.errno\n")],
     "a read that fails so is EIO, not a missing record", P),
    ("a request believes the static object", [("                if _errno(e) in REFUSED:\n", "                if e.errno in REFUSED:\n")],
     "a request that fails so is EIO, not refused", P),
    ("a failed write believes the static object", [("        e = OSError(EIO, getattr(e, \"errno\", None))\n",
                                                     "        e = e if e.errno else OSError(EIO)\n"),
                                                    ("    return e is not SHARED and len(e.args) > 0\n", "    return len(e.args) > 0\n")],
     "a write that fails so is EIO", P),
    ("a failed write without memory has no errno", [("        raise e if _sound(e) else FAILED\n", "        raise e\n")],
     "also if there is no memory for the EIO", P),
    ("result() passes the static object on", [("    return e is not SHARED and len(e.args) > 0\n", "    return len(e.args) > 0\n")],
     "result() does not pass such an error on", P),
    ("a call passes the static object on", [("    raise e if _sound(e) else NO_MEMORY\n", "    raise e\n")],
     "nor does a call that is refused", P),
    ("result() raises the static object", [("                    raise NO_MEMORY  #", "                    raise MemoryError  #")],
     "result() without memory is a MemoryError", P),
)

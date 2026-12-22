# SPDX-License-Identifier: Apache-2.0
#
# Defects that memory.py must catch: what one failed allocation can do to a
# record or a request (experiment/launcher/test/run.py describes the format).
P = "zeniba_ctfstore.py"
MUTANTS = (
    ("a read without memory counts as a missing record",
     [("                return f.read(min(size, limit) + 1)\n        except OSError as e:\n",
       "                return f.read(min(size, limit) + 1)\n        except MemoryError:\n            return None\n"
       "        except OSError as e:\n")],
     "second player, allocation n:", P),
    ("a write without memory is reported as done",
     [("    _commit(_store, name, rec)\n",
       "    try:\n        _commit(_store, name, rec)\n    except OSError:\n        pass\n")],
     "first award, allocation n:", P),
    ("a request without memory has no result",
     [("            finally:\n                a[0] = n  #", "            if failed is None or type(failed) is OSError:\n                a[0] = n  #")],
     "first award, allocation n:", P),
)

# The line that ends a mutant's run at its first right failure (ctfkit.py).
_TOP = "# SPDX-License-Identifier: Apache-2.0\n"
MUTANTS = tuple((m[0], m[1] + [(_TOP, _TOP + "# must: " + m[2] + "\n")]) + m[2:] for m in MUTANTS)

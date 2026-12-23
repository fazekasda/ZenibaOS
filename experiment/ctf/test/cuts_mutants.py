# SPDX-License-Identifier: Apache-2.0
#
# Defects that cuts.py must catch: one safeguard of zeniba_ctfstore removed
# at a time (experiment/launcher/test/run.py describes the format).
P = "zeniba_ctfstore.py"
MUTANTS = (
    ("a save writes settings.json in place",
     [("    _write(SETTINGS_TMP, raw)\n", "    _write(SETTINGS, raw)\n    _write(SETTINGS_TMP, raw)\n")],
     "the next boot has a whole document", P),
    ("settings.new is not promoted", [("    if promote:\n", "    if False:\n")],
     "the next boot has a whole document", P),
    ("a broken settings.new is promoted",
     [("raw, data is not None and path == SETTINGS_TMP)", "raw, path == SETTINGS_TMP and SETTINGS_TMP[-3:] in str(os.listdir(zv.APPS_DIR + \"/ctf\")))")],
     "over a broken settings.new alone, cut at 1: the next boot has a whole document", P),
    ("settings.new is not written first",
     [("    _write(SETTINGS_TMP, raw)\n", "    _remove(SETTINGS)\n    _write(SETTINGS_TMP, raw)\n")],
     "the next boot has a whole document", P),
    ("a record is removed before it is replaced",
     [("    os.rename(tmp, path)\n", "    _remove(path)\n    os.rename(tmp, path)\n")],
     "the next boot has the old or the new record", P),
    ("an award is acknowledged before it is stored",
     [("    _commit(_store, name, rec)\n",
       "    try:\n        _commit(_store, name, rec)\n    except OSError:\n        pass\n")],
     "what was acknowledged is kept", P),
    ("a failed save is reported as done",
     [("        _commit(_replace, raw, data is not None and path == SETTINGS_TMP)\n",
       "        try:\n            _commit(_replace, raw, data is not None and path == SETTINGS_TMP)\n"
       "        except OSError:\n            pass\n")],
     "a save that returned is kept", P),
)

# The line that ends a mutant's run at its first right failure (ctfkit.py).
_TOP = "# SPDX-License-Identifier: Apache-2.0\n"
MUTANTS = tuple((m[0], m[1] + [(_TOP, _TOP + "# must: " + m[2] + "\n")]) + m[2:] for m in MUTANTS)

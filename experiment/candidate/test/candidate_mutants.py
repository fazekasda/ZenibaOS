# SPDX-License-Identifier: Apache-2.0
"""Mutants for run.py --fixture candidate. Same format as
experiment/launcher/test/mutants.py: (label, [(old, new), ...], text a
failing check must contain, file in <src>). Each pattern must occur exactly
once in that file."""

MUTANTS = (
    ("U04 also claims home",
     [("    sh.on(\"step\", lambda: slow_poll(sh))\n",
       "    sh.on(\"step\", lambda: slow_poll(sh))\n    sh.on(\"home\", lambda gen: False)\n")],
     "all five extensions attached",
     "zeniba_power.py"),
)

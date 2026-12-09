# SPDX-License-Identifier: Apache-2.0
"""Mutants for run.py --fixture refapps. Same format as
experiment/launcher/test/mutants.py: (label, [(old, new), ...], text a
failing check must contain, file in <src>). Each pattern must occur exactly
once in that file. Files under <src>/apps are named "apps/...". """

MUTANTS = (
    ("Sleep row not registered",
     [("    sh.add_row(ROW_SLEEP, \"Sleep\", sleep, \"Stop apps and Wi-Fi. Any button restarts the saved apps.\")\n",
       "    pass\n")],
     "rows in order",
     "zeniba_power.py"),
)

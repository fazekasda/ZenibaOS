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
    ("facade handed over without the start event",
     [("    rc = sh.z.post(WORKER, p.gen, EV_NET, 0)\n", "    rc = 0\n")],
     "the worker's transfer ends OK",
     "zeniba_netapi.py"),
    ("no minute limit",
     [("    return net.ticks_diff(net.ticks_ms(), S[\"last\"]) >= PERIOD_MS\n", "    return True\n")],
     "at most 10 requests in 10 virtual minutes",
     "apps/minutely/worker.py"),
    ("missed minutes replayed",
     [("    S[\"last\"] = now\n", "    S[\"last\"] = now if S[\"last\"] is None else S[\"last\"] + PERIOD_MS\n")],
     "exactly one follow-up request",
     "apps/minutely/worker.py"),
    ("next answered at once",
     [("    if value == \"next\" and len(S[\"waiting\"]) < WAITING_MAX:\n", "    if False:\n")],
     "PEER_GONE after the worker stops",
     "apps/minutely/worker.py"),
    ("wake press delivered to the app",
     [("        _light(sh, BACKLIGHT_ON)\n        sh.log(\"screen on\")\n",
       "        _light(sh, BACKLIGHT_ON)\n        sh.log(\"screen on\")\n        sh.z.post(0, sh.fg_gen, 0x4201, keys)\n")],
     "the wake press is consumed",
     "zeniba_power.py"),
    ("sleep ignores a failed quiesce",
     [("    if not sh.quiesce():\n", "    if not (sh.quiesce() or True):\n")],
     "sleep refused while a slot does not stop",
     "zeniba_power.py"),
    ("wake without start_defaults",
     [("    sh.start_defaults()\n", "    pass\n")],
     "wake restarts the saved apps with higher generations",
     "zeniba_power.py"),
)

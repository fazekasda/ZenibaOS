# SPDX-License-Identifier: Apache-2.0
"""The U01 mutants for run.py --fixture shell: each removes one safeguard
from a copy of zeniba_shell.py and must fail a check of shell.py that
mentions its reason.

Each entry is (label, [(old, new), ...], text a failing check must
contain[, file in <src>]); old must occur exactly once. Patterns rebased
onto the seam refactor (U01 shell seams) keep their meaning: see the PR.
"""
# label, [(old, new), ...], text a failing check must contain
MUTANTS = (
    ("foreground launched before the worker",
     [("            if wk is not None:\n                self.spawn(wk[2], WORKER_START_MS, wk[3].id)\n"
       "            if fg is not None:\n                self.launch_foreground(fg[2], fg[3].id)\n",
       "            if fg is not None:\n                self.launch_foreground(fg[2], fg[3].id)\n"
       "            if wk is not None:\n                self.spawn(wk[2], WORKER_START_MS, wk[3].id)\n")],
     "before the foreground launched"),
    ("Wi-Fi joined before the foreground",
     [("            self.wifi = None\n        self.start_saved(sel[\"worker\"], sel[\"foreground\"])\n"
       "        self.start_network()\n",
       "            self.wifi = None\n        self.start_network()\n"
       "        self.start_saved(sel[\"worker\"], sel[\"foreground\"])\n")],
     "after the foreground ran"),
    ("disk-mode boot not checked first",
     [("        if zd is not None and zd.disk_boot():\n", "        if False:\n")],
     "disk screen"),
    ("recovery gesture ignored",
     [("        if held & GESTURE_MASK:\n", "        if False:\n")],
     "recovery with the reason"),
    ("unusable public volume not sent to recovery",
     [("        if zv.needs_recovery():\n            self.log(\"public volume unusable",
       "        if False:\n            self.log(\"public volume unusable")],
     "recovery on screen"),
    ("a failed foreground keeps the display",
     [("                self.note(\"fg_stopped\", reason=reason, detail=detail)\n                self.open_launcher(why)\n",
       "                self.note(\"fg_stopped\", reason=reason, detail=detail)\n                pass\n")],
     "the launcher"),
    ("a failed worker stops the boot",
     [("                self.note(\"wk_skipped\", why=wk[1])\n",
       "                self.note(\"wk_skipped\", why=wk[1])\n                return\n")],
     "the clock"),
    ("launches use only the boot registration",
     [("        why = self.register(FG_REF if role == \"foreground\" else WORKER_REF, root, entry)\n",
       "        why = None\n")],
     "extra packages launched"),
    ("registration does not wait out a pending launch",
     [("                if e.args[0] != EBUSY:\n", "                if True:\n")],
     "waits the launch out"),
    ("disk mode requested without stopping the apps",
     [("            zd.request(stop=self.stop_all, log=print)\n",
       "            zd.request(log=print)\n")],
     "both slots free"),
    ("format without stopping the apps",
     [("            if not self.stop_guests():\n                self.note(\"format_refused\")\n",
       "            if False:\n                self.note(\"format_refused\")\n")],
     "stopped before the first format write"),
    ("format with a slot still occupied",
     [("            if not self.stop_guests():\n                self.note(\"format_refused\")\n",
       "            if not self.stop_guests() and False:\n                self.note(\"format_refused\")\n")],
     "format refused"),
    ("disk mode with a slot still occupied",
     [("        if not self.stop_guests():\n            self.reason = \"An app did not stop; USB disk mode",
       "        if not self.stop_guests() and False:\n            self.reason = \"An app did not stop; USB disk mode")],
     "disk mode refused"),
    ("recovery disk mode without the stop",
     [("runtime: the network started at boot is shut down too.\n                return self.disk_request()\n",
       "runtime: the network started at boot is shut down too.\n                return zr.disk_mode(print)\n")],
     "network is shut down before the disk-mode reset"),
    ("incompatible package launched",
     [("            root, entry = p.launch(role)\n        except ValueError as e:\n            why = e.args[0]",
       "            root, entry = p.root, getattr(p, role)\n        except ValueError as e:\n            why = e.args[0]")],
     "eink"),
    ("Home not latched",
     [("            self.z.press_home()\n", "            pass\n")],
     "Home"),
    ("format after one press",
     [("        if self.presses < 3:\n", "        if False:\n")],
     "nothing written"),
    ("a stopped worker's reason is not kept",
     [("            self.worker_note = \"%s %s\" % (self.wk_label, stop_text(reason, detail))\n", "")],
     "reason is kept"),
)

# SPDX-License-Identifier: Apache-2.0
"""The mutants of format_apps.py, for experiment/launcher/test/run.py. The
first one is the shell without format-stops-apps.patch."""
STOP = "        elif not self.stop_apps():\n            self.note(\"format_refused\")\n"
# label, [(old, new), ...], text a failing check must contain
MUTANTS = (
    ("settings format without stopping the apps",
     [(STOP, STOP.replace("not self.stop_apps()", "False"))],
     "both slots free before the settings format"),
    ("settings format with a slot still occupied",
     [(STOP, STOP.replace("not self.stop_apps()", "not self.stop_apps() and False"))],
     "the settings format is refused"),
    ("settings format with a stopped app's file still open",
     [("        gc.collect()\n        self.pump(0)", "        self.pump(0)")],
     "no file of a stopped app closes after the format"),
)

# SPDX-License-Identifier: Apache-2.0
"""The mutants of format_apps.py, for experiment/launcher/test/run.py. The
first and the fourth are the shell without format-stops-apps.patch. The check
itself has a seventh, MicroPython without readonly-erase.patch."""
STOP = "        elif not self.stop_apps():\n            self.note(\"format_refused\")\n"
DROP = "        self.drop_files(zv.PUBLIC_ROOT if"
COLLECT = "        gc.collect()\n        self.pump(0)\n"
READONLY = "                fs.mount(True, False)"
# label, [(old, new), ...], text a failing check must contain
MUTANTS = (
    ("settings format without stopping the apps",
     [(STOP, STOP.replace("not self.stop_apps()", "False"))],
     "both slots free before the settings format"),
    ("settings format with a slot still occupied",
     [(STOP, STOP.replace("not self.stop_apps()", "not self.stop_apps() and False"))],
     "the settings format is refused"),
    ("settings format with a stopped app's file still open",
     [(DROP, "        if self.confirm == \"format_public\":\n    " + DROP)],
     "settings volume: a file that outlived the format changes nothing"),
    ("app volume format with a stopped app's file still open",
     [(DROP, "        if self.confirm != \"format_public\":\n    " + DROP)],
     "app volume: no file of a stopped app closes after the format"),
    ("a format without the collection",
     [(COLLECT, "")],
     "no file of a stopped app closes after the format"),
    ("a format that leaves the old volume its write method",
     [(READONLY, "                pass")],
     "app volume: a file that outlived the format changes nothing"),
)

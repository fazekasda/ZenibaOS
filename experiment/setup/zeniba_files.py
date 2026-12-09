# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS U03: the file browser (step 1 scaffold; step 3 replaces this
# file with the full module).
ROW_FILES = 220


def _open(sh, keys):
    sh.message = "Files: next step"


def attach(sh):
    sh.add_row(ROW_FILES, "Files", _open, "Browse /system.")

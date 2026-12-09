# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS U04: screen off and sleep (step 1 scaffold; step 6 replaces this
# file with the full module).
ROW_BLANK = 300
ROW_SLEEP = 310


def blank(sh, keys):
    sh.message = "Screen off: next step"


def sleep(sh, keys):
    sh.message = "Sleep: next step"


def attach(sh):
    sh.add_row(ROW_BLANK, "Screen off", blank, "Panel off; apps keep running. Any button wakes.")
    sh.add_row(ROW_SLEEP, "Sleep", sleep, "Stop apps and Wi-Fi. Any button restarts the saved apps.")

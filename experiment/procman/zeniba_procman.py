# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS U02: the process manager (step 1 scaffold; step 2 replaces this
# file with the full module).
ROW_PROCS = 100


def _open(sh, keys):
    sh.message = "Processes: next step"


def _detail(sh):
    return "Both slots, owners, stop and resume."


def attach(sh):
    sh.add_row(ROW_PROCS, "Processes", _open, _detail)

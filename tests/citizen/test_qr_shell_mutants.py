# SPDX-License-Identifier: Apache-2.0
"""Mutants for run.py --fixture test_qr_shell.py, in the format of
experiment/launcher/test/mutants.py. Each must make the fixture fail."""

CQR = "apps/citizen/cqr.py"
MUTANTS = (
    ("cqr imports a module that apps cannot see",
     [("SIZE = 120  #", "import zeniba_ui\n\nSIZE = 120  #")], "the app runs", CQR),
    ("a payload over the limit is cut to fit",
     [("    data = payload.encode()\n", "    data = payload.encode()[:152]\n")],
     "a refused link leaves the frame to the app", CQR),
    ("the square is painted before the payload is checked",
     [("    code = encode(payload)\n", "    board.fill(0, 0, SIZE, SIZE, WHITE)\n    code = encode(payload)\n")],
     "a refused link leaves the frame to the app", CQR),
)

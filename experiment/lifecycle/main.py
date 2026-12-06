# SPDX-License-Identifier: Apache-2.0
#
# Replaces the vendor main.py in the ZenibaOS P08 lifecycle image. Runs the
# lifecycle gate once, then returns to the REPL. Ctrl-D (soft reset) runs it
# again. Without /zeniba-net.json it runs the offline scenarios only.
import zeniba_p08

zeniba_p08.main()

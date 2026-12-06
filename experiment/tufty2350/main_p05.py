# SPDX-License-Identifier: Apache-2.0
#
# Replaces the vendor main.py in the ZenibaOS P05 experiment image. Instead of
# the Badgeware launcher it runs the per-instance loader experiment once, then
# returns to the REPL. Ctrl-D (soft reset) runs it again.
import zeniba_p05

zeniba_p05.main()

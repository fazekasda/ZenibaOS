# SPDX-License-Identifier: Apache-2.0
#
# Replaces the vendor main.py in the ZenibaOS P04 experiment image. Instead of
# the Badgeware launcher it runs the threaded VM experiment once, then returns
# to the REPL. Ctrl-D (soft reset) runs it again.
import zeniba_experiment

zeniba_experiment.main()

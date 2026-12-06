# SPDX-License-Identifier: Apache-2.0
#
# Replaces the vendor main.py in the ZenibaOS P07 experiment image. Runs the
# network service experiment once, then returns to the REPL. Ctrl-D (soft
# reset) runs it again. Without /zeniba-net.json it reports SKIP and stops.
import zeniba_net_experiment

zeniba_net_experiment.main()

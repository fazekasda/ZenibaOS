# SPDX-License-Identifier: Apache-2.0
#
# Host stand-in for the badge's _zeniba_net C module (DNS table) in the U01
# shell fixtures. Counts init() calls; no transfer in these fixtures needs
# DNS.
inits = [0]


def init():
    inits[0] += 1


def dns_stats():
    return (0,) * 8

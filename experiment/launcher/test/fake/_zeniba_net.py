# SPDX-License-Identifier: Apache-2.0
#
# Host stand-in for the badge's _zeniba_net C module (DNS table) in the U01
# shell fixtures. Counts init() calls in _inits; no transfer in these
# fixtures needs DNS, so the lookups raise NotImplementedError. The public
# names are those of modzeniba_net.c's table (test/fake_names.py).
_inits = [0]
DNS_SLOTS = 4


def init():
    _inits[0] += 1


def dns_stats():
    return (0,) * 8


def _absent(*args):
    raise NotImplementedError("DNS is not modelled by the _zeniba_net stand-in")


dns_start = dns_poll = dns_cancel = _absent

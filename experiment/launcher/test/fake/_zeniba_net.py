# SPDX-License-Identifier: Apache-2.0
#
# Host stand-in for the badge's _zeniba_net C module (DNS table and Wi-Fi
# scan) in the U01 shell fixtures. Counts init() calls in _inits; no
# transfer in these fixtures needs DNS and none scans, so those calls raise
# NotImplementedError. The public names are those of modzeniba_net.c's table
# (test/fake_names.py).
_inits = [0]
DNS_SLOTS = 4
SCAN_MAX = 16
SCAN_ETIMEDOUT = -103
SCAN_ECANCELLED = -104
SCAN_ELOST = -105


def init():
    _inits[0] += 1


def dns_stats():
    return (0,) * 8


def scan_active():
    return False


def scan_stats():
    return (0,) * 12


def _absent(*args):
    raise NotImplementedError("DNS and scans are not modelled by the _zeniba_net stand-in")


dns_start = dns_poll = dns_cancel = _absent
scan_start = scan_poll = scan_results = scan_cancel = _absent

# SPDX-License-Identifier: Apache-2.0
#
# Host stand-in for zeniba_net_device.Port in the U01 shell fixtures: a
# radio on the _zeniba stand-in's virtual clock. The fixture sets RADIO:
# "up_after" milliseconds after a join the link comes up, or None for a
# network that never answers (the service's join deadline then fails it).
# Every construction and join is recorded with its virtual time, so a
# fixture can show the association started after the foreground.
# utc_year() reads the fake board's always-on timer, so a boot with the
# timer at 2021 fails the service's MIN_UTC_YEAR check.
import _zeniba
import _zeniba_board

RADIO = {"up_after": 0}
log = []


class _Lock:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Port:
    def __init__(self):
        log.append(("port", _zeniba._ticks_ms()))
        self.joined = None
        self.ssid = None

    def ticks_ms(self):
        return _zeniba._ticks_ms()

    def ticks_us(self):
        return _zeniba._ticks_ms() * 1000

    def ticks_add(self, a, b):
        return a + b

    def ticks_diff(self, a, b):
        return a - b

    def ticks_diff_us(self, a, b):
        return a - b

    def utc_year(self):
        return _zeniba_board._aon_year()

    def allocate_lock(self):
        return _Lock()

    def join(self, config):
        self.joined = _zeniba._ticks_ms()
        self.ssid = config["ssid"]
        log.append(("join", self.joined))

    def leave(self):
        log.append(("leave", _zeniba._ticks_ms()))
        self.joined = None

    def link_up(self):
        up = RADIO["up_after"]
        return self.joined is not None and up is not None and _zeniba._ticks_ms() - self.joined >= up

    def join_failed(self):
        return False

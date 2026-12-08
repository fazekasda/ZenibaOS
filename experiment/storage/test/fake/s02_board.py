# SPDX-License-Identifier: Apache-2.0
#
# Stand-ins for the S02 bench (zeniba_s02.main) on the host: the board and
# the flash service statistics. Used by bench.py and bench_net.py.
import time

import rp2


class Board:
    """A frame finishes frame_us after present(), whatever the CPU does, like
    the DMA and its interrupt. sync=True counts it at present(): no frame
    can finish inside a save window then."""
    WIDTH, HEIGHT = 160, 120

    def __init__(self, frame_us=300, sync=False):
        self.frame_us = frame_us
        self.sync = sync
        self.started = []

    def init(self):
        return 0, 0

    def fill(self, *a):
        pass

    def text(self, *a):
        pass

    def rgb(self, r, g, b):
        return (r << 16) | (g << 8) | b

    def present(self):
        self.started.append(time.ticks_add(time.ticks_us(), 0 if self.sync else self.frame_us))
        return 0

    def ready(self):
        return True

    def stats(self):
        now = time.ticks_us()
        return {"frames": sum(1 for t in self.started if time.ticks_diff(now, t) >= 0), "frame_us_max": 30000}


class Flash:
    """The service statistics; units are the fake flash's erases and programs.
    guarded=False stands for an image whose DMA ownership guard is missing."""

    def __init__(self, guarded=True):
        self.guarded = guarded

    def partitions(self):
        return (("private", 0xF00000, 0xFE000, True),)

    def reset_stats(self):
        return self.stats()

    def stats(self):
        return {"critical_sections": rp2.counts["erase"] + rp2.counts["program"], "err_EVERIFY": 0,
                "stall_max_us": 1000, "dma_guarded": 1 if self.guarded else 0}

# SPDX-License-Identifier: Apache-2.0
#
# The Wi-Fi scan of the bench app "scantest", used by its foreground and by its
# worker. begin() scans at once, from start(), where a network service that does
# not run yet must refuse it as busy. step() then tries again twice a second
# until a scan ends. It counts networks and never prints a name.
import time

import zeniba_wifiscan

EVERY_MS = 500
TRIES = 60  # half a minute of refusals


class Scan:
    def __init__(self, who):
        self.who = who
        self.scanner = zeniba_wifiscan.Scanner()
        self.tries = self.busy = self.slowest = 0
        self.first = None  # the answer to the first try
        self.other = []  # each reason that is not "busy", once
        self.found = None  # how many networks, after a scan that ended well
        self.waiting = self.over = False

    def begin(self):
        self.tries += 1
        t = time.ticks_ms()
        ok = self.scanner.start()
        self.slowest = max(self.slowest, time.ticks_diff(time.ticks_ms(), t))
        self.waiting = ok
        if self.first is None:
            self.first = "accepted" if ok else self.scanner.reason
        if not ok:
            self.refused()

    def refused(self):
        reason = self.scanner.reason
        if reason == "busy":
            self.busy += 1
        elif reason not in self.other:
            self.other.append(reason)
        if self.tries >= TRIES:
            self.end()

    def step(self):
        """True when something changed."""
        if self.over:
            return False
        if not self.waiting:
            self.begin()
            return True
        state = self.scanner.poll()
        if state == "scanning":
            return False
        self.waiting = False
        if state == "done":
            self.found = len(self.scanner.results())
            self.end()
        else:
            self.refused()
        return True

    def end(self):
        self.over = True
        print("SCANTEST %s: %s" % (self.who, ", ".join(self.lines())))

    def lines(self):
        if self.found is not None:
            last = "FOUND %d" % self.found
        elif self.over:
            last = "NO SCAN ENDED WELL"
        else:
            last = "scanning" if self.waiting else "trying again"
        return ["first try %s" % self.first, "tries %d" % self.tries, "busy %d" % self.busy,
                "other %s" % (" ".join(sorted(self.other)) or "none"), "slowest call %d ms" % self.slowest, last]

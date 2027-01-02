# SPDX-License-Identifier: Apache-2.0
"""The checks of milestone M1 in the emulator. `rust/boot-check m1` builds what
this needs and calls it. CI does not run it.

  apps      `hello` and `ticker` of rust/apps talk to each other, and HOME ends
            `hello`
  stops     HOME ends each program of `stops/` at several moments: the time from
            HOME to the end of the process, and the tick of `ticker`
  job       the time of a fixed job on core 1 with an idle system and beside two
            busy programs

All times are the virtual time of the emulator, which is not that of a badge:
its memory delays are fixed numbers of cycles and it is not cycle exact.
"""

import argparse
import os
import re
import sys
import tempfile

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import check  # noqa: E402
from check import mkflash, smoke  # noqa: E402

APPS = os.path.join(check.ROOT, "rust", "apps")
STOPS = os.path.join(HERE, "stops")
# Milliseconds after the call has begun at which HOME is pressed. One press can
# fall into a good moment.
OFFSETS = (500, 513, 547, 631, 770)
# The time from HOME to the end of the process, at least and at most, in ms. M1
# asks for 100. An `on_exit` that never returns has its 500 ms, which the
# supervisor counts in whole ms.
CASES = {"endless": (0, 100), "sorting": (0, 100), "generator": (0, 100), "parsing": (0, 100),
         "catching": (0, 100), "hanging_exit": (495, 600)}
# The longest time between two ticks of 100 ms, in ms.
GAP_LIMIT = 200
BUSY = {"app.json": '{"background": "back.py"}\n', "main.py": "",
        "back.py": "print('busy: running')\nwhile True:\n    pass\n"}
TICK = re.compile(r"^ticker: (\d+) at (\d+) ms$", re.M)
HOME = re.compile(r"^m1: home at (\d+) us$", re.M)
DROPPED = re.compile(r"^m1: front dropped at (\d+) us, longest turn since HOME (\d+) us and (\d+) us$", re.M)
JOB = re.compile(r"^job: \d+ us in steps, interrupted time included, of (\d+) us$", re.M)


def folder(name):
    """The files of an app of rust/apps."""
    files = {}
    for entry in sorted(os.listdir(os.path.join(APPS, name))):
        with open(os.path.join(APPS, name, entry)) as f:
            files[entry] = f.read()
    return files


class Milestone(check.Check):
    def __init__(self, a, host):
        super().__init__(a, host)
        self.layout = mkflash.DEFAULT_LAYOUT

    def boot(self, run, uf2, apps, limit):
        """A script and a new flash file whose drive holds `apps`."""
        check.LIMITS[run] = limit
        flash = os.path.join(self.a.keep, run + ".bin")
        check.app_flash(uf2, flash, self.layout, self.host, apps)
        return smoke.Script(run, {}, self.a.keep, console_limit="%ds" % limit), flash

    def ticks(self, run, log):
        """The longest time between two ticks of `log`, in ms."""
        ticks = [(int(n), int(at)) for n, at in TICK.findall(log)]
        if len(ticks) < 2:
            self.failures.append("%s: ticker did not tick" % run)
            return 0
        if [n for n, _ in ticks] != list(range(ticks[0][0], ticks[0][0] + len(ticks))):
            self.failures.append("%s: the log lacks ticks" % run)
        gap = max(later - earlier for (_, earlier), (_, later) in zip(ticks, ticks[1:]))
        if gap > GAP_LIMIT:
            self.failures.append("%s: %d ms between two ticks" % (run, gap))
        return gap

    def apps(self):
        s, flash = self.boot("apps", self.a.uf2, {"hello": folder("hello"), "ticker": folder("ticker")}, 20)
        s.console("hello: ticks 5,")
        self.press(s, "a")
        # For the answer to A, on whatever count it comes.
        s.add("wait", "500ms")
        self.press(s, "home")
        s.add("wait", "500ms")
        self.press(s, "b")
        log = self.play(s, flash, "button B Release at", 1,
                        ["hello: ticks None, answer None", "notice of Background0: Ok(())", "hello: bye"])
        if not re.search(r"^hello: ticks \d+, answer \d+$", log, re.M):
            self.failures.append("apps: hello has no answer of ticker")
        self.ticks("apps", log)
        self.stacks("apps", log)

    def stop(self, case, offset):
        """HOME `offset` ms after the call of `case` has begun: the time to the
        end of the process, the longest turns of the owners and the longest time
        between two ticks, or None."""
        run = "%s-%d" % (case, offset)
        with open(os.path.join(STOPS, case + ".py")) as f:
            front = {"app.json": "{}\n", "main.py": f.read()}
        s, flash = self.boot(run, self.a.uf2, {"hello": front, "ticker": folder("ticker")}, 30)
        s.console("stop: call")
        s.add("wait", "%dms" % offset)
        self.press(s, "home")
        # For the end, which an `on_exit` may hold for 500 ms, and for the
        # ticks after it. The line of the end can come before that of the
        # release, so the script does not wait for it.
        s.add("wait", "1s")
        self.press(s, "b")
        log = self.play(s, flash, "button B Release at", 1, ["stop: bye"])
        if "crash " in log:
            self.failures.append("%s: the console shows a fault" % run)
        home, dropped = HOME.search(log), DROPPED.search(log)
        if not home or not dropped:
            self.failures.append("%s: the console has no times of the stop" % run)
            return None
        # The call had begun and not returned when HOME came.
        before = re.findall(r"^stop: (call|back)$", log[:home.start()], re.M)
        if before[-1:] != ["call"]:
            self.failures.append("%s: HOME did not fall into the call" % run)
        took = (int(dropped[1]) - int(home[1])) / 1000
        least, most = CASES[case]
        if not least <= took <= most:
            self.failures.append("%s: the process ended %.1f ms after HOME, expected %d to %d"
                                 % (run, took, least, most))
        # Without the ticks of the time in which the programs load.
        gap = self.ticks(run, log[log.index("stop: call"):])
        return took, int(dropped[2]) / 1000, int(dropped[3]) / 1000, gap

    def stops(self):
        for case in CASES:
            found = [result for result in (self.stop(case, offset) for offset in OFFSETS) if result]
            if not found:
                continue
            took, front, back, gap = (max(column) for column in zip(*found))
            print("boot-check: m1: %s: worst of %d: HOME to the end %.1f ms, longest turn since HOME "
                  "%.1f ms in front and %.1f ms behind, longest time between ticks %d ms"
                  % (case, len(found), took, front, back, gap))

    def job_time(self, run, apps):
        s, flash = self.boot(run, self.a.job_uf2, apps, 60)
        s.console("job: ")
        log = self.play(s, flash, "job: ", 1, [])
        if log.count("busy: running") != len(apps) - 1:
            self.failures.append("%s: not every busy program ran" % run)
        found = JOB.search(log)
        if not found:
            self.failures.append("%s: the job did not end" % run)
            return None
        return int(found[1])

    def job(self):
        idle = {"hello": folder("hello")}
        alone = self.job_time("job-alone", idle)
        beside = self.job_time("job-beside", {**idle, "ticker": BUSY, "busy": BUSY})
        if not alone or not beside:
            return
        share = 100 * alone / beside
        print("boot-check: m1: job: %.0f ms with an idle system (not an empty core), %.0f ms beside two busy "
              "programs: %.0f %% of the time alone" % (alone / 1000, beside / 1000, share))
        if share < 50:
            self.failures.append("job: it has %.0f %% beside two busy programs, less than half" % share)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--emulator", required=True)
    p.add_argument("--uf2", required=True, help="the image with `m1`")
    p.add_argument("--job-uf2", required=True, help="the image with `m1-job`")
    p.add_argument("--keep", required=True, help="folder for the flash files and logs")
    p.add_argument("--sandbox", required=True, metavar="BWRAP")
    a = p.parse_args()
    a.board = os.path.join(check.ROOT, "tools", "sim", "tufty.yaml")
    a.keep = smoke.keep_folder(a.keep, who="boot-check")
    if os.listdir(a.keep):
        sys.exit("boot-check: use a new folder for --keep: %s is not empty" % a.keep)

    with tempfile.TemporaryDirectory(prefix="boot-check-host-") as host:
        m = Milestone(a, host)
        m.apps()
        m.stops()
        m.job()
        for failure in m.failures:
            print("boot-check: " + failure)
        print("boot-check: m1: %s" % ("FAILED" if m.failures else "ok"))
        return 1 if m.failures else 0


if __name__ == "__main__":
    sys.exit(main())

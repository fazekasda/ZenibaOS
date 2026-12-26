#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Recovery and the wearer's workflow on the emulated badge (emulator task
E13b): the steps H4.02, H4.03/H5.11, H5.02, H5.05 to H5.07, H5.10 and H5.13 of
docs/v1-hardware-validation.md, with apps/clock and apps/minutely. See README.md, "Recovery and the wearer's workflow".

Runs. A, B and K are flash files; two chains of runs go at the same time.

  keep    K, a copy of the new A, a settings volume that does not mount: recovery, and fewer than
          three presses of B write nothing
  format  A: the three presses (H4.02)
  boot    A: choose and save the boot apps (H5.02). B is a copy of A after it.
  held    B: C held at reset, nothing starts (H4.03, H5.11)
  busy    B: both start; HOME, and delete the package of the running worker
  wear    A: HOME, stop the worker, delete its package (H5.05 to H5.07), and
          cut the clock in half
  broken  A, two boots: the broken clock returns to the launcher (H5.10); the
          repaired clock starts and shows a moving time (H5.13)

Screens are compared with what our own shell draws on the unix port
(workflow_screens.py), with smoke.py's script, sandbox and comparison. What the
screen cannot show is read back from the badge at the Python prompt.
"""

import argparse
import concurrent.futures
import hashlib
import os
import re
import shutil
import subprocess
import sys
import time

import mkflash
import smoke
from workflow_walks import CLOCK_FRAMES, CLOCK_SET, WALKS

# Virtual seconds that a run may take.
RUN_SECONDS = {"keep": 40, "format": 90, "boot": 30, "held": 12, "busy": 60, "wear": 60, "broken": 60}
BOOTS = {"broken": 2}
# The runs with smoke.py's -flash-busy report: core 1 has a worker while the
# badge writes its flash.
BUSY_RUNS = ("busy", "wear")
CONSOLE_LIMIT = "12s"
PIXEL_LIMIT = "30s"  # the format of the settings volume is inside one wait
# Between the two pictures of the running clock.
CLOCK_GAP = 3
# --fault: what is broken on purpose, by the run that must then fail.
FAULTS = {
    "third-press": "keep",  # three more presses, which format the private volume
    "public-file": "format",  # a file on the public volume
    "no-worker": "boot",  # the selection saved again without a worker
    "no-gesture": "held",  # C is not held
    "package-kept": "busy",  # the package's folder is there after its delete
    "clock-changed": "wear",  # one more line in clock's main.py
    "not-repaired": "broken",  # the clock stays cut in half
    "wrong-reference": "wear",  # four pixels of one expected screen
}

IMPORTS = "import _zeniba as z, zeniba_storage as t, zeniba_settings as s, os, hashlib, binascii"
CLOCK_PATH = "/system/apps/clock/main.py"
BACKUP = "/clock.bak"  # on the private volume, where Files does not show it


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_sha(tag, path):
    return "print('R %s', binascii.hexlify(hashlib.sha256(open('%s','rb').read()).digest()).decode())" % (tag, path)


def read_selection():
    return "v = s.load(); print('R selection', v['foreground'], v['worker'], v['source'])"


SLOTS = "print('R slots', z.occupant(0), z.occupant(1), z.phase(0), z.phase(1))"
# Starts and stops as each core's own dispatcher counts them, (core 0, core 1).
COUNTS = "print('R counts', *z.stats()['launches'], *z.stats()['stops'])"
APPS = "print('R apps', sorted(os.listdir('/system/apps')))"


def walk(s, name):
    for i, button in enumerate(WALKS[name].split(), 1):
        s.button(button.lstrip("~"))
        if button.startswith("~"):
            s.add("wait", smoke.SETTLE)
        else:
            s.screen("%s-%d" % (name, i))


def stop_shell(s):
    """Ctrl-C: the shell stops and the Python prompt comes."""
    s.add("console", "\x03")
    s.console(">>> ")


def ask(s, *lines):
    """Types Python lines at the prompt, all at once: the serial port holds
    them back. A wait after each line would cost seconds of computer time,
    because an emulated prompt beside a running worker is slow."""
    s.add("console", "".join(line + "\r" for line in lines))


def done(s):
    """The line that ends the run, spelled so that the echo of the typing does
    not match it."""
    ask(s, "print('smoke-' + 'done')")


def reset(s):
    """machine.reset() at the prompt, where the shell stopped."""
    s.add("console", "import machine; machine.reset()\r")
    s.last = [0] * (smoke.WIDTH * smoke.HEIGHT)


# ---- the runs ----

def script(run, screens, keep, fault=None):
    s = smoke.Script(run, screens, keep, console_limit=CONSOLE_LIMIT, pixel_limit=PIXEL_LIMIT)
    if run in ("keep", "format"):
        s.screen("unmounted")
        walk(s, run)
        if fault == "third-press":
            # The cancel leaves the menu at its first row.
            for button in ("down", "down", "a", "b", "b", "b"):
                s.button(button)
                s.add("wait", "3s")  # the format is in the last one
        stop_shell(s)
        if fault == "public-file":
            ask(s, "f = open('/system/fault.txt','w'); f.write('x'); f.close()")
        if run == "format":
            ask(s, IMPORTS, "print('R private', *t.private_state())", read_selection())
    elif run == "boot":
        s.screen("fresh")
        walk(s, "boot")
        stop_shell(s)
        if fault == "no-worker":
            ask(s, IMPORTS, "s.save('clock', None)")
        ask(s, IMPORTS, "print('R private', *t.private_state())", read_selection())
    elif run == "held":
        if fault != "no-gesture":
            s.add("press", "c")
        s.console("recovery gesture (C held)")
        s.screen("held")
        s.add("release", "c")
        stop_shell(s)
        # Without a runtime, occupant() raises instead of naming an instance.
        ask(s, "import _zeniba as z, zeniba_storage as t", "print('R private', *t.private_state())",
            "exec(\"try:\\n print('R slots', z.occupant(0), z.occupant(1))\\n"
            "except RuntimeError as e:\\n print('R noruntime', e)\")")
    elif run == "busy":
        s.screen("both")
        walk(s, "busy")
        stop_shell(s)
        if fault == "package-kept":
            ask(s, "import os; os.mkdir('/system/apps/minutely')")
        ask(s, IMPORTS, SLOTS, COUNTS, read_selection(), APPS)
    elif run == "wear":
        s.screen("both")
        walk(s, "wear")
        stop_shell(s)
        if fault == "clock-changed":
            ask(s, "f = open('%s','a'); f.write('#'); f.close()" % CLOCK_PATH)
        ask(s, IMPORTS, SLOTS, COUNTS, read_selection(), APPS, read_sha("clock", CLOCK_PATH))
        # H5.09, as the next run needs it: the first half of the file, and the
        # whole file kept aside.
        ask(s, "d = open('%s','rb').read()" % CLOCK_PATH,
            "f = open('%s','wb'); f.write(d); f.close()" % BACKUP,
            "f = open('%s','wb'); f.write(d[:len(d)//2]); f.close()" % CLOCK_PATH, read_sha("cut", CLOCK_PATH))
    elif run == "broken":
        s.screen("broken")
        walk(s, "broken")
        stop_shell(s)
        ask(s, IMPORTS, SLOTS, "import _zeniba_board as b")
        if fault != "not-repaired":
            ask(s, "f = open('%s','wb'); f.write(open('%s','rb').read()); f.close()" % (CLOCK_PATH, BACKUP))
        ask(s, "os.remove('%s')" % BACKUP, read_sha("repaired", CLOCK_PATH),
            "print('R rtc', b.rtc_set('%s'))" % CLOCK_SET)
        reset(s)
        s.console("foreground clock launched")
        s.screen("running")
        s.add("wait", "%ds" % CLOCK_GAP, "running")
        later = os.path.join(keep, "broken-later.png")
        s.add("screenshot", later, "running")
        s.shots.append(("running", later))
        stop_shell(s)
        ask(s, IMPORTS, SLOTS)
    done(s)
    return s


# ---- what the console must say ----

class Log:
    def __init__(self, text):
        self.text = text
        self.failures = []

    def fail(self, what):
        self.failures.append(what)

    def has(self, line, times=None):
        n = self.text.count(line)
        if n == 0 or times is not None and n != times:
            self.fail("the console shows %r %d times, expected %s" % (line, n, times or "at least once"))

    def lacks(self, *words):
        for word in words:
            if word in self.text:
                self.fail("the console shows %r" % word)

    def order(self, *patterns):
        """Each pattern is found after the one before."""
        at = 0
        for p in patterns:
            m = re.search(p, self.text[at:], re.M)
            if not m:
                self.fail("the console lacks %r at its place in %r" % (p, patterns))
                return
            at += m.end()

    def read(self, tag, count=1):
        """The values that the badge printed for tag, or [None] * count."""
        found = re.findall(r"^R %s(?: (.*))?$" % tag, self.text, re.M)
        if len(found) != count:
            self.fail("the badge printed 'R %s' %d times, expected %d" % (tag, len(found), count))
            return [None] * count
        return found

    def expect(self, tag, *values):
        found = self.read(tag, len(values))
        if None not in found and found != list(values):
            self.fail("read back from the badge: %s is %r, expected %r" % (tag, found, list(values)))

    def launched(self, what):
        """The instance numbers of 'what ... as instance N'."""
        return re.findall(r"%s as instance (\d+)" % re.escape(what), self.text)


BOTH_SAVED = "boot selection foreground='clock' worker='minutely' (saved)"
# The order of a boot that starts both (H5.02's next boot).
BOTH_ORDER = (re.escape(BOTH_SAVED), r"worker Minutely spawned as instance \d+",
              r"foreground clock launched as instance \d+")


def check(image, run, text, files):
    """Failures from the console of a run that the emulator finished. files:
    the SHA-256 of clock's main.py, whole and cut."""
    log = Log(text)
    if run != "held":
        for name in smoke.EXTENSIONS[image]:
            log.has("extension zeniba_%s attached" % name)
    if run in ("busy", "wear"):
        # Named here again, so that a change of BUSY_RUNS cannot drop the
        # report without a failure.
        log.has('msg="flash busy" ')
    if run == "keep":
        log.has("private volume not mounted")
        log.lacks("launched", "spawned")
    elif run == "format":
        log.expect("private", "formatted format_private")
        log.expect("selection", "None None default")
    elif run == "boot":
        log.expect("private", "mounted ")
        log.has("boot apps saved foreground='clock' worker='minutely'", 1)
        log.expect("selection", "clock minutely saved")
    elif run == "held":
        log.has("recovery gesture (C held): saved apps not started")
        # Nothing started: no app or worker, no extension, no saved selection
        # read and no join. Run busy boots the same flash file without C.
        log.lacks("launched as", "spawned as", "extension ", "boot selection", "Wi-Fi ")
        log.expect("private", "mounted ")
        log.expect("noruntime", "call init() first")
        if re.search("^R slots", text, re.M):
            log.fail("the badge has a runtime after a C-held boot")
    elif run == "busy":
        log.order(*BOTH_ORDER)
        worker = log.launched("worker Minutely spawned")
        log.order(r"stopping worker of minutely \(instance %s\)" % (worker[-1] if worker else r"\d+"),
                  r"worker Minutely stopped", r"deleted package minutely")
        # The clock is held and the worker slot free. Core 1's own dispatcher
        # retired the one worker it had started.
        slots = log.read("slots")[0]
        if slots is not None and (slots.split()[0] == "0" or slots.split()[1:] != ["0", "3", "0"]):
            log.fail("after the delete the worker slot should be free: %r" % slots)
        log.expect("counts", "1 1 0 1")
        log.expect("selection", "clock None saved")
        log.expect("apps", "['clock']")
    elif run == "wear":
        log.order(*BOTH_ORDER)
        fg = log.launched("foreground clock launched")
        # The whole number: gen=1 is not gen=10.
        log.order(r"procman: Home gen=%s(?!\d)" % (fg[0] if fg else r"\d+"))
        log.has("worker Minutely stopped", 1)
        log.order(r"procman: Home gen=", r"worker Minutely stopped", r"deleted package minutely")
        log.lacks("stopping ")  # the delete found nothing running
        # H5.06: the same clock instance, still held, and no worker.
        if fg:
            log.expect("slots", "%s 0 3 0" % fg[0])
        log.has("foreground clock launched", 1)
        # Core 1's own dispatcher retired the one worker it had started.
        log.expect("counts", "1 1 0 1")
        log.expect("selection", "clock None saved")
        log.expect("apps", "['clock']")
        log.expect("clock", files["whole"])
        log.expect("cut", files["cut"])
    elif run == "broken":
        log.has("foreground clock failed to start: AttributeError", 1)
        log.order(r"foreground clock failed to start: ", r"^R repaired ",
                  r"boot selection foreground='clock' worker=None \(saved\)", r"foreground clock launched")
        slots, after = log.read("slots", 2)
        if slots is not None:
            if slots != "0 0 0 0":
                log.fail("H5.10: both slots should be free, occupant and phase are %r" % slots)
            if after.split()[0] == "0" or after.split()[1:] != ["0", "2", "0"]:
                log.fail("H5.13: the clock alone should run: %r" % after)
        log.expect("repaired", files["whole"])
        log.expect("rtc", "0")
    # hwbench fails H5.05 on a slow Home hook (HF13).
    log.lacks(*smoke.FORBIDDEN, "hook of zeniba_procman took")
    # Our own Ctrl-C can interrupt the shell, once at each boot.
    rest = smoke.INTERRUPTED.sub("", text, count=BOOTS.get(run, 1))
    forbidden = [t for t in smoke.FORBIDDEN_CTF if run != "broken" or t != "failed to start"]
    log.failures += ["the console shows %r" % t for t in forbidden if t in rest]
    listed = {"zeniba_%s" % n for n in smoke.EXTENSIONS[image]}
    attached = set(re.findall(r"^ZenibaOS: extension (\S+) attached", text, re.M))
    log.failures += ["the console shows an unlisted extension %s" % n for n in sorted(attached - listed)]
    return log.failures


def clock_moved(screens, first, later):
    """Both pictures of the running clock are one of its frames, and the second
    one is about CLOCK_GAP seconds after the first."""
    names = ["running"] + ["running.%02d" % i for i in range(1, CLOCK_FRAMES)]
    at = []
    for png in (first, later):
        if not smoke.regular(png):
            return ["H5.13: the emulator wrote no picture of the clock"]
        found = smoke.read_png(png)
        at.append(next((i for i, n in enumerate(names) if smoke.difference(screens[n], found) is None), None))
    if None in at or not CLOCK_GAP - 1 <= at[1] - at[0] <= CLOCK_GAP + 1:
        return ["H5.13: the time on the screen should move by about %d s: the frames are %r" % (CLOCK_GAP, at)]
    return []


# ---- the flash files ----

def private_range(defs):
    return defs["ZF_PRIVATE_OFFSET"], defs["ZF_PRIVATE_OFFSET"] + defs["ZF_PRIVATE_BYTES"]


def public_range(defs):
    return defs["ZF_PUBLIC_OFFSET"], defs["ZF_PUBLIC_OFFSET"] + defs["ZF_PUBLIC_BYTES"]


def read_bytes(path):
    if not smoke.regular(path):
        raise ValueError("%s is not a file" % path)
    with open(path, "rb") as f:
        return f.read()


def check_flash(run, before, after, defs):
    """What the flash file must show: the emulator writes it at a reset of the
    badge and at the end of a run."""
    lo, hi = public_range(defs)
    plo, phi = private_range(defs)
    if run == "held" and after != before:
        return ["H5.11: recovery wrote to the flash file"]
    if run == "keep" and after != before:
        at = next(i for i in range(len(before)) if before[i] != after[i])
        return ["H4.02: flash changed without the third press, first at 0x%06x" % at]
    if run == "format":
        out = []
        if after[lo:hi] != before[lo:hi]:
            out.append("H4.02: the format changed the public volume")
        if after[plo:phi] == before[plo:phi]:
            out.append("H4.02: the private partition is unchanged in the flash file")
        return out
    return []


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--name", required=True, choices=sorted(smoke.EXTENSIONS), help="the image")
    p.add_argument("--emulator", required=True)
    p.add_argument("--board", required=True, help="tufty.yaml")
    p.add_argument("--uf2", required=True)
    p.add_argument("--apps", required=True, help="apps folder with clock and minutely")
    p.add_argument("--layout", required=True)
    p.add_argument("--screens", required=True, help="folder with the expected .ppm files")
    p.add_argument("--reproduce", required=True, help="command that runs this again, for the failure text")
    p.add_argument("--report", help="folder for report.txt and the console logs")
    p.add_argument("--keep", help="keep the flash files and every screenshot in this folder")
    p.add_argument("--sandbox", metavar="BWRAP", help="run the emulator in this bubblewrap")
    p.add_argument("--fault", choices=sorted(FAULTS), help="break something on purpose, to see the check fail")
    a = p.parse_args(argv)

    start = time.monotonic()
    screens = {f[:-4]: smoke.read_ppm(os.path.join(a.screens, f)) for f in os.listdir(a.screens)
               if f.endswith(".ppm")}
    if a.fault == "wrong-reference":
        # The last screen of the run, away from the points waited for.
        screens["wear-12"] = list(screens["wear-12"])
        screens["wear-12"][2 * smoke.WIDTH + 300:2 * smoke.WIDTH + 304] = [0xF800] * 4
    keep = smoke.keep_folder(a.keep, "sim-workflow")
    if a.report:
        os.makedirs(a.report, exist_ok=True)
    if a.sandbox:
        probe = subprocess.run(smoke.sandbox(a.sandbox, keep) + [sys.executable, "-c", "pass"],
                               stdin=subprocess.DEVNULL, capture_output=True, text=True)
        if probe.returncode:
            sys.exit("sim-workflow: cannot start the sandbox, so the emulator is not run. Unprivileged user"
                     " namespaces may be disabled.\n" + probe.stderr.strip())

    _, defs = mkflash.read_layout(a.layout)
    with open(os.path.join(a.apps, "clock", "main.py"), "rb") as f:
        clock = f.read()
    files = {"whole": sha(clock), "cut": sha(clock[: len(clock) // 2])}
    flash = {n: os.path.join(keep, n + ".bin") for n in ("a", "b", "k")}
    mkflash.build(a.uf2, flash["a"], apps=a.apps, layout=a.layout)
    # A settings volume that is not erased and does not mount: the badge
    # formats an erased one by itself.
    with open(flash["a"], "r+b") as f:
        f.seek(private_range(defs)[0])
        f.write(b"\x5a" * 8192)

    def copy(source, target):
        # Never write through what the emulator may have left there.
        if os.path.lexists(flash[target]):
            os.remove(flash[target])
        with open(flash[target], "xb") as f:
            f.write(read_bytes(flash[source]))

    def one(run, name):
        """(report text, failed)"""
        before = read_bytes(flash[name])
        s = script(run, screens, keep, a.fault if FAULTS.get(a.fault) == run else None)
        failures, log, wall, virtual = smoke.play(a, s, flash[name], 0, RUN_SECONDS[run], BOOTS.get(run, 1),
                                                   busy=run in BUSY_RUNS)
        if not any(x.startswith("the emulator exited") for x in failures):
            failures += check(a.name, run, log, files)
            failures += check_flash(run, before, read_bytes(flash[name]), defs)
            if run == "broken":
                failures += clock_moved(screens, s.shots[-2][1], s.shots[-1][1])
        text = "%-7s %s  wall %.1f s, virtual %s" % (
            run, "FAIL" if failures else "ok  ", wall, "unknown" if virtual is None else "%.1f s" % virtual)
        if a.report:
            with open(os.path.join(a.report, run + ".log"), "w") as f:
                f.write(smoke.scrub(log[-200_000:]))
        if failures:
            text = "\n".join([text] + failures + ["last console lines:", smoke.tail(log), "reproduce with:",
                                                 "    " + a.reproduce])
        return text, bool(failures)

    def chain(runs):
        """Runs that build on each other: the first failure ends them."""
        out = []
        for run, name in runs:
            out.append(one(run, name))
            if out[-1][1]:
                break
        return out

    report = ["tufty2350-sim-workflow: %s" % a.name]
    failed = False
    copy("a", "k")
    # Two emulators at a time, each chain on a flash file of its own. The
    # second pair starts from what the first one left in a.
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        for phase in ((("keep", "k"),), (("format", "a"), ("boot", "a"))), (
                (("held", "b"), ("busy", "b")), (("wear", "a"), ("broken", "a"))):
            if failed:
                break
            if phase[0][0][0] == "held":
                copy("a", "b")
            for results in pool.map(chain, phase):
                for text, bad in results:
                    failed = failed or bad
                    report.append(text)
                    print(smoke.scrub(text), flush=True)
    report.append("total %.1f s wall" % (time.monotonic() - start))
    report.append("result: %s" % ("FAIL" if failed else "ok"))
    print("\n".join(report[-2:]))
    if a.report:
        with open(os.path.join(a.report, "report.txt"), "w") as f:
            f.write(smoke.scrub("\n".join(report) + "\n"))
    if not a.keep:
        shutil.rmtree(keep, ignore_errors=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

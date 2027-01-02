# SPDX-License-Identifier: Apache-2.0
"""Boots the Rust image in the emulator from a flash file and checks what it
logs and shows. `rust/boot-check` builds what this needs and calls it.

  first    fresh flash: both volumes, the test picture, the notice over it, the
           picture again, and the buttons
  second   the same flash file: the private volume is there, not formatted again
  planted  the image with a panic after 5 s: the restart, the page of the fault,
           and the buttons that close it
  timers   the image whose core 1 sets short timers all the time: the display
           and the buttons go on past the limit of their watchdog party
  app      the image that loads an app in the foreground and in the background
           from its folder of the drive, each with an import

The expected screens come from `boot_screens`, which runs our compositor on the
computer. The runner and the picture comparison are those of tools/sim.

The emulator can write to the folder of --keep and may leave symlinks there.
The expected screens are drawn in a folder of the host that it never sees, and a
file that is written into --keep is created anew.
"""

import argparse
import os
import re
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools", "sim"))

import mkflash  # noqa: E402
import smoke  # noqa: E402

BUTTONS = {"a": "A", "b": "B", "c": "C", "up": "Up", "down": "Down", "home": "Home"}
# Virtual seconds. The notice comes after 5 s and stays for 5 s, the panic comes
# after 5 s. A run ends at its last line, so these are only limits.
LIMITS = {"first": 20, "second": 8, "planted": 12, "timers": 12, "app": 12}
# The folder that the image with `test-app` loads. The helper is longer than
# one read of the drive.
APP = {
    "app.json": '{"background": "back.py"}\n',
    "main.py": "import ipc\nimport time\nimport zeniba\nimport helper\n"
               "def bye():\n    print('app: front exits')\n"
               "zeniba.on_exit(bye)\n"
               "print('app: front says %d' % helper.total())\n"
               "print('app: name is %s' % zeniba.name())\n"
               # Bytes from the other program, more than the stream holds.
               "while True:\n"
               "    try:\n"
               "        mine, theirs = ipc.stream('boot-check', 'r', size=4096)\n"
               "        break\n"
               "    except ipc.Missing:\n"
               "        time.sleep_ms(50)\n"
               "ipc.request('boot-check', theirs)\n"
               "got = bytearray()\n"
               "while True:\n"
               "    part = mine.read(512)\n"
               "    if not part:\n"
               "        break\n"
               "    got += part\n"
               "print('app: front read %d bytes, sum %d' % (len(got), sum(got)))\n"
               "with ipc.request('boot-check', None) as buf:\n"
               "    print('app: front sees %d shared bytes, sum %d' % (buf.size, sum(buf.view())))\n"
               "for kind, button in zeniba.events():\n"
               "    if button == zeniba.A:\n"
               "        print('app: front got A %s' % ('down' if kind == zeniba.PRESS else 'up'))\n",
    "back.py": "import ipc\nimport time\nimport zeniba\nimport helper\nprint('app: back says %d' % helper.total())\n"
               "zeniba.notify('Back', 'hello')\nprint('app: back notified')\n"
               "service = ipc.serve('boot-check')\n"
               "end, call = service.recv()\n"
               "call.reply(None)\n"
               "data = memoryview(bytes(range(250)) * 24)\n"
               "while data:\n"
               "    data = data[end.write(data):]\n"
               "end.close()\n"
               "buf = ipc.buffer(2000)\n"
               "data = memoryview(bytes(range(200)) * 10)\n"
               "while data:\n"
               "    data = data[buf.write(data):]\n"
               "buf.seal()\n"
               "value, call = service.recv()\n"
               "call.reply(buf.grant(call))\n"
               "buf.close()\n"
               "while True:\n    time.sleep_ms(50)\n",
    "helper.py": "".join("def f%d():\n    return %d\n" % (i, i) for i in range(1, 41))
                 + "def total():\n    return f1() + f40()\n",
}
NOTICE_LIMIT = "8s"
CRASH = re.compile(r"^crash 1: Panic core 0 after (\d+) ms, pc ([0-9a-f]{8}) lr ([0-9a-f]{8})$", re.M)
PANIC_AT = re.compile(r"^  line (\d+) (.+)$", re.M)
# How deep the stacks have been, and the bytes that must stay free on each.
STACKS = re.compile(r"^stack: core 0 (\d+) of (\d+), core 1 (\d+) of (\d+)$", re.M)
STACK_MARGIN = 4096
# What the record of the planted panic must say. The page is drawn from the
# logged values, so they are checked here first.
IMAGE_MAIN = "crates/zeniba-image/src/main.rs"
PANIC_TEXT = IMAGE_MAIN + ": planted"
PLANT_AFTER_MS = 5_000
# A press that the compositor hands on, to an app or as HOME.
ROUTED = re.compile(r"^input: (?:App\((\w+), Press\)|(Home)\(Press\))", re.M)
# The names of the files that a check leaves in the folder of --keep.
KEPT = re.compile(r"flash\.bin|(first|second|planted|timers|app)[-.].*")


def panic_line():
    with open(os.path.join(ROOT, "rust", IMAGE_MAIN)) as f:
        lines = [n for n, text in enumerate(f, 1) if 'panic!("planted")' in text]
    if len(lines) != 1:
        sys.exit("boot-check: %s has no one line that plants the panic" % IMAGE_MAIN)
    return lines[0]


def record_faults(crash, at):
    """What the logged record of the planted panic gets wrong."""
    uptime, pc, lr = crash
    wrong = []
    line = str(panic_line())
    if at != (line, PANIC_TEXT):
        wrong.append("the record says line %s %s, expected line %s %s" % (*at, line, PANIC_TEXT))
    latest = LIMITS["planted"] * 1000
    if not PLANT_AFTER_MS <= int(uptime) <= latest:
        wrong.append("the record has an uptime of %s ms, expected %d to %d ms" % (uptime, PLANT_AFTER_MS, latest))
    # A panic has no exception frame to take these from.
    if int(pc, 16) or int(lr, 16):
        wrong.append("the record of a panic has pc %s and lr %s, expected zero" % (pc, lr))
    return wrong


class Check:
    def __init__(self, a, host):
        self.a = a
        # A folder that is not in the sandbox.
        self.host = host
        self.failures = []

    def draw(self, *fault):
        """Draws the expected screens with our own code."""
        subprocess.run([self.a.screens, self.host, *fault], check=True)
        names = ("fault",) if fault else ("test", "notice", "blank")
        return {n: smoke.read_ppm(os.path.join(self.host, n + ".ppm")) for n in names}

    def script(self, run, screens):
        return smoke.Script(run, screens, self.a.keep, console_limit="4s", pixel_limit="4s")

    def press(self, s, button):
        """A press, and the line of its release."""
        s.button(button)
        s.console("button %s Release at" % BUTTONS[button])

    def play(self, s, flash, last_line, boots, lines):
        """Runs the script. The run ends when the console shows last_line."""
        # The runner waits for one last line, which in tools/sim comes from a
        # Python prompt. This image has none.
        smoke.DONE = last_line
        start = time.monotonic()
        failures, log, _, virtual = smoke.play(self.a, s, flash, 0, LIMITS[s.run], boots)
        print("boot-check: %s: %.1f virtual s, %.1f s" % (s.run, virtual or 0, time.monotonic() - start))
        path = os.path.join(self.a.keep, s.run + ".log")
        if os.path.lexists(path):
            os.remove(path)
        with open(path, "x") as f:
            f.write(log)
        failures += ["the console lacks %r" % line for line in lines if line not in log]
        if failures:
            failures.append("end of the console:\n" + smoke.tail(log))
        self.failures += ["%s: %s" % (s.run, f) for f in failures]
        return log

    def first(self, flash, screens):
        s = self.script("first", screens)
        s.console("public volume: mounted")
        s.screen("test")
        s.pixel_limit = NOTICE_LIMIT
        s.screen("notice")
        s.screen("test")
        order = ("home", "b", "c", "up", "down", "a")
        for button in order[:-1]:
            self.press(s, button)
        s.screen("test")
        # Last, because the run ends at the line of its release.
        self.press(s, order[-1])
        lines = ["private volume: was blank, formatted and mounted", "public volume: mounted",
                 "core 1: started", "panel: ", "power: USB", "clock: not set",
                 "psram: 8388608 bytes"]
        lines += ["button %s Press at" % n for n in BUTTONS.values()]
        log = self.play(s, flash, "input: App(A, Release)", 1, lines)
        # One press ends before the next starts, so the order tells which button
        # each routed press came from.
        routed = [app or home for app, home in ROUTED.findall(log)]
        expected = [BUTTONS[n] for n in order]
        if routed != expected:
            self.failures.append("first: the presses were routed as %s, expected %s"
                                 % (" ".join(routed) or "none", " ".join(expected)))
        for bad in ("crash ", "starts that failed", "no change is possible"):
            if bad in log:
                self.failures.append("first: the console shows %r" % bad)
        self.stacks("first", log)

    def stacks(self, run, log):
        marks = STACKS.findall(log)
        if not marks:
            self.failures.append("%s: the console does not say how deep the stacks were" % run)
            return
        # They only grow, so the last line has the deepest marks.
        deep0, size0, deep1, size1 = map(int, marks[-1])
        print("boot-check: %s: stacks: core 0 %d of %d, core 1 %d of %d" % (run, deep0, size0, deep1, size1))
        for core, deep, size in ((0, deep0, size0), (1, deep1, size1)):
            if size - deep < STACK_MARGIN:
                self.failures.append("%s: core %d has %d bytes of stack left" % (run, core, size - deep))

    def second(self, flash, screens):
        s = self.script("second", screens)
        s.console("public volume: mounted")
        s.screen("test")
        self.press(s, "a")
        self.play(s, flash, "button A Release at", 1,
                  ["private volume: mounted", "public volume: mounted"])

    def timers(self, flash, screens):
        s = self.script("timers", screens)
        s.console("public volume: mounted")
        s.screen("test")
        # Longer than the 3 s after which a display that stands still restarts
        # the badge.
        s.add("wait", "5s")
        self.press(s, "b")
        s.add("wait", "2s")
        # Last, because the run ends at the line of its release.
        self.press(s, "a")
        log = self.play(s, flash, "button A Release at", 1,
                        ["button B Release at", "button A Release at"])
        if "crash " in log:
            self.failures.append("timers: the console shows a fault")

    def app(self, flash, screens):
        s = self.script("app", screens)
        s.console("app: front sees 2000 shared bytes, sum 199000")
        # For the background one, and for the line with the stacks.
        s.add("wait", "2s")
        # The app in front gets the button.
        self.press(s, "a")
        s.console("app: front got A up")
        # HOME is the system's: it ends the app, and on_exit runs first.
        self.press(s, "home")
        log = self.play(s, flash, "app: front exits", 1,
                        ["app: front says 41", "app: back says 41", "app: back notified",
                         "app: name is boot-check", "app: front read 6000 bytes, sum 747000",
                         "app: front sees 2000 shared bytes, sum 199000",
                         "notice of Background0: Ok(())", "app: front got A down",
                         "app: front got A up", "app: front exits"])
        if "crash " in log:
            self.failures.append("app: the console shows a fault")
        self.stacks("app", log)

    def planted(self, flash, screens):
        s = self.script("planted", screens)
        s.pixel_limit = s.console_limit = "8s"
        s.screen("test")
        s.console("crash 1: ")
        # The page is drawn before the log is read. Its text has the address and
        # the time of this run, so it is compared after the run.
        s.add("wait", "500ms")
        fault = os.path.join(self.a.keep, "planted-fault.png")
        s.add("screenshot", fault)
        self.press(s, "a")
        s.add("wait", smoke.SETTLE)
        blank = os.path.join(self.a.keep, "planted-blank.png")
        s.add("screenshot", blank)
        self.press(s, "home")
        for path in (fault, blank):
            if os.path.lexists(path):
                os.remove(path)
        log = self.play(s, flash, "button Home Release at", 2,
                        ["crash 1: Panic core 0", "starts that failed before this one: 1",
                         "page Fault answered: Continue"])
        crash, at = CRASH.search(log), PANIC_AT.search(log)
        if not crash or not at:
            self.failures.append("planted: the console has no full record of the panic")
            return
        # A record that is wrong is not drawn: its page would match it.
        wrong = record_faults(crash.groups(), at.groups())
        if wrong:
            self.failures += ["planted: " + w for w in wrong]
            return
        screens.update(self.draw(*crash.groups(), *at.groups()))
        for name, path in (("fault", fault), ("blank", blank)):
            failure = smoke.compare(name, screens, path)
            if failure:
                self.failures.append("planted: " + failure)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--emulator", required=True)
    p.add_argument("--uf2", required=True)
    p.add_argument("--planted-uf2", required=True)
    p.add_argument("--timers-uf2", required=True)
    p.add_argument("--app-uf2", required=True)
    p.add_argument("--screens", required=True, help="the boot_screens program")
    p.add_argument("--keep", required=True, help="folder for the flash files, pictures and logs")
    p.add_argument("--sandbox", required=True, metavar="BWRAP")
    p.add_argument("--fault", choices=("wrong-reference",), help="break something on purpose, to see the check fail")
    a = p.parse_args()
    a.board = os.path.join(ROOT, "tools", "sim", "tufty.yaml")
    a.keep = smoke.keep_folder(a.keep, who="boot-check")

    with tempfile.TemporaryDirectory(prefix="boot-check-host-") as host:
        # The emulator can change everything in this folder, so it must hold nothing
        # that the computer runs or trusts: no build, no scripts, not the folder
        # of the screens.
        other = sorted(n for n in os.listdir(a.keep) if not KEPT.fullmatch(n))
        if other:
            sys.exit("boot-check: use a new folder for --keep, or that of an earlier check: %s has %s"
                     % (a.keep, other[0]))
        return run(a, host)


def app_flash(uf2, path, layout, host, apps=None):
    """A new flash file whose drive holds `apps`: for each folder under
    `rust-apps/` its files and their text. Without `apps`, that of [`APP`]."""
    mkflash.build(uf2, path, layout=layout)
    offset = mkflash.read_layout(layout)[1]["ZF_PUBLIC_OFFSET"]
    drive = "%s@@%d" % (path, offset)
    source = tempfile.mkdtemp(prefix="app-", dir=host)
    env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": source, "MTOOLS_SKIP_CHECK": "1"}

    def mtools(*command):
        subprocess.run(command, env=env, check=True, stdin=subprocess.DEVNULL, timeout=30)

    mtools("mmd", "-i", drive, "::rust-apps")
    for app, texts in (apps or {"boot-check": APP}).items():
        here = os.path.join(source, app)
        os.mkdir(here)
        files = []
        for name, text in texts.items():
            files.append(os.path.join(here, name))
            with open(files[-1], "x") as f:
                f.write(text)
        folder = "::rust-apps/" + app
        mtools("mmd", "-i", drive, folder)
        mtools("mcopy", "-i", drive, *files, folder + "/")


def run(a, host):
    check = Check(a, host)
    screens = check.draw()
    if a.fault == "wrong-reference":
        # 16 pixels in a corner, away from the points that the script waits for.
        screens["test"] = list(screens["test"])
        for y in range(2, 6):
            screens["test"][y * smoke.WIDTH + 300:y * smoke.WIDTH + 304] = [0xF800] * 4

    layout = mkflash.DEFAULT_LAYOUT
    flash = os.path.join(a.keep, "flash.bin")
    mkflash.build(a.uf2, flash, layout=layout)
    check.first(flash, screens)
    # One planted mistake needs one run to show.
    if not a.fault:
        if not check.failures:
            check.second(flash, screens)
        planted = os.path.join(a.keep, "planted.bin")
        mkflash.build(a.planted_uf2, planted, layout=layout)
        check.planted(planted, screens)
        timers = os.path.join(a.keep, "timers.bin")
        mkflash.build(a.timers_uf2, timers, layout=layout)
        check.timers(timers, screens)
        app = os.path.join(a.keep, "app.bin")
        app_flash(a.app_uf2, app, layout, host)
        check.app(app, screens)

    for failure in check.failures:
        print("boot-check: " + failure)
    print("boot-check: %s" % ("FAILED" if check.failures else "ok"))
    return 1 if check.failures else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Boots one firmware image in the emulator, presses buttons and checks the
screen (emulator task E05). See README.md, "Smoke check".

Emulator runs on one flash file. For v1-candidate and netnative:

  first     fresh flash: launcher, open the clock, HOME, save a setting
  reset     the screen is painted red, then machine.reset() at the prompt: the
            launcher comes back, and the script goes on across the restart
  second    the setting is read back and nothing is formatted
  recovery  C held at reset: the recovery screen, the setting is still there

netnative then takes two more runs on a new flash file, with Citizen and the
CTF app on the drive (--pair-apps). Both slots load at boot, one app on each
core, with a PSRAM delay (HF16):

  pair-save  save citizen and ctf in the boot slots
  pair-boot  Citizen launches and draws its name card; Processes shows that the
             worker runs; the worker has got its network object

For ctf, with Citizen and the CTF app on the drive and a PSRAM delay:

  save      fresh flash: save citizen and ctf in the boot slots
  boot      both start; Citizen asks the CTF worker; CTF Controls

The expected screens are PPM files that replay.c drew from our own draw calls
(smoke_screens.py). Screens are compared pixel by pixel in RGB565, with no
tolerance. Every wait has a limit in virtual time.
"""

import argparse
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zlib

import mkflash

WIDTH, HEIGHT = 320, 240
CLOCK_HZ = 250_000_000  # clk_sys of the badge and of the emulator, patch 0013
# Virtual time, about three times what a good run needs, so that a failing run
# ends early. A good first run is done after 4.4 s, the others after 2.2 s.
CONSOLE_LIMIT = "4s"  # shorter than the shortest run, or it could not fire
PIXEL_LIMIT = "4s"
# The runs that save something. In them an erase and a program take this long,
# fixed values of the order of the real part's typical ones, and the emulator
# reports every access to flash or PSRAM in that time.
SAVES = ("first", "second", "save", "pair-save")
FLASH_BUSY = "45ms,1ms"
RUN_SECONDS = {"first": 16, "reset": 12, "second": 6, "recovery": 6, "save": 12, "boot": 60, "pair-save": 12, "pair-boot": 60}
RUNS = {"ctf": ("save", "boot")}  # the other images: ALL_RUNS
ALL_RUNS = ("first", "reset", "second", "recovery")
# A run boots once, except the one that resets the badge.
BOOTS = {"reset": 2}
# The CTF image parses in PSRAM, so it waits longer.
LIMITS = {"boot": "20s", "pair-boot": "20s"}
SETTLE = "300ms"  # after the first pixels of a new screen arrive
DONE = "smoke-done"
# Exit codes of rp2350sim.
EXITS = {3: "a core halted", 4: "the last line never came, so a step did not finish", 5: "wall-clock limit",
         6: "the script failed", 9: "flash or PSRAM was accessed during an erase or program"}


# ---- pictures ----
# A picture is a list of WIDTH * HEIGHT RGB565 values, row by row.

def read_ppm(path):
    """A panel picture as replay.c writes it: RGB565 scaled to 8 bits."""
    with open(path, "rb") as f:
        data = f.read()
    head = b"P6 %d %d 255\n" % (WIDTH, HEIGHT)
    if not data.startswith(head) or len(data) != len(head) + WIDTH * HEIGHT * 3:
        raise ValueError("%s: not a %dx%d panel image" % (path, WIDTH, HEIGHT))
    p = data[len(head):]
    return [round(p[i] * 31 / 255) << 11 | round(p[i + 1] * 63 / 255) << 5 | round(p[i + 2] * 31 / 255)
            for i in range(0, len(p), 3)]


def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if pa <= pb and pa <= pc else b if pb <= pc else c


def read_png(path):
    """An emulator screenshot: 8-bit RGB or RGBA, which holds RGB565 shifted
    into the high bits."""
    with open(path, "rb") as f:
        data = f.read()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("%s: not a PNG" % path)
    at, header, idat = 8, None, b""
    while at < len(data):
        size, kind = struct.unpack_from(">I4s", data, at)
        body = data[at + 8:at + 8 + size]
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
        at += 12 + size
    width, height, depth, colour, _, _, interlace = header
    if (width, height, depth, interlace) != (WIDTH, HEIGHT, 8, 0) or colour not in (2, 6):
        raise ValueError("%s: unexpected PNG format %r" % (path, header))
    step = 3 if colour == 2 else 4
    raw, stride = zlib.decompress(idat), width * step
    previous, pixels = bytearray(stride), []
    for y in range(height):
        kind = raw[y * (stride + 1)]
        row = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride):
            a = row[i - step] if i >= step else 0
            b = previous[i]
            c = previous[i - step] if i >= step else 0
            row[i] = (row[i] + (0, a, b, (a + b) // 2, _paeth(a, b, c))[kind]) & 255
        previous = row
        pixels += [row[i] >> 3 << 11 | row[i + 1] >> 2 << 5 | row[i + 2] >> 3 for i in range(0, stride, step)]
    return pixels


def difference(expected, found):
    """(number of differing pixels, (x0, y0, x1, y1) around them), or None."""
    at = [i for i in range(len(expected)) if expected[i] != found[i]]
    if not at:
        return None
    xs, ys = [i % WIDTH for i in at], [i // WIDTH for i in at]
    return len(at), (min(xs), min(ys), max(xs) + 1, max(ys) + 1)


def text_view(expected, found, box, cols=72, rows=30):
    """The differing region as letters, one per cell of the picture, expected
    and found. A letter is a colour. The cell shows the pixel that differs if
    one does, so a single wrong pixel stays visible."""
    x0, y0, x1, y1 = box
    step = max(2, -(-(x1 - x0) // cols), -(-(y1 - y0) // rows))
    colours = {}

    def letter(c):
        if c not in colours:
            colours[c] = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"[min(len(colours), 61)]
        return colours[c]

    lines = {"expected": [], "found": []}
    for y in range(y0, y1, step):
        row = {"expected": "", "found": ""}
        for x in range(x0, x1, step):
            cell = [j * WIDTH + i for j in range(y, min(y + step, y1)) for i in range(x, min(x + step, x1))]
            i = next((i for i in cell if expected[i] != found[i]), cell[0])
            row["expected"] += letter(expected[i])
            row["found"] += letter(found[i])
        for k in row:
            lines[k].append(row[k])
    out = ["one letter is %d x %d pixels, colours in RGB565: %s"
           % (step, step, " ".join("%s=%04x" % (v, k) for k, v in colours.items()))]
    for k in ("expected", "found"):
        out += ["%s:" % k] + ["  |%s|" % line for line in lines[k]]
    return "\n".join(out)


def wait_points(before, after, count=3):
    """Pixels that tell the screen `after` from the screen `before`, spread
    over the region that changes."""
    at = [i for i in range(len(after)) if before[i] != after[i]]
    if not at:
        return []
    return [(at[k] % WIDTH, at[k] // WIDTH, after[at[k]]) for k in
            sorted({len(at) * (n + 1) // (count + 1) for n in range(count)})]


# ---- one emulator run ----

def hex888(c):
    """The 8-bit colour the emulator reports for an RGB565 value."""
    return "#%02x%02x%02x" % (c >> 11 << 3, (c >> 5 & 63) << 2, (c & 31) << 3)


class Script:
    def __init__(self, run, screens, keep, console_limit=None, pixel_limit=None):
        self.run, self.screens, self.keep = run, screens, keep
        self.console_limit = console_limit or LIMITS.get(run, CONSOLE_LIMIT)
        self.pixel_limit = pixel_limit or LIMITS.get(run, PIXEL_LIMIT)
        self.steps, self.shots, self.at = [], [], []
        self.last = [0] * (WIDTH * HEIGHT)

    def add(self, kind, value, waiting_for=None):
        self.steps.append({kind: value})
        self.at.append(waiting_for)

    def console(self, text):
        self.add("wait_console", {"text": text, "timeout": self.console_limit})

    def screen(self, name, unlike=None):
        """Waits for a screen and takes a picture of it. unlike: a screen that
        may come before it and differs in little."""
        picture = self.screens[name]
        # Of a moving screen, wait for pixels that every frame has.
        frames = variants(self.screens, name)
        stable = [c if all(f[i] == c for f in frames) else self.last[i] for i, c in enumerate(picture)]
        points = wait_points(self.last, stable)
        if unlike:
            points += wait_points(self.screens[unlike], picture)
        for x, y, c in points:
            self.add("wait_pixel", {"x": x, "y": y, "color": hex888(c), "tolerance": 0,
                                    "timeout": self.pixel_limit}, name)
        self.add("wait", SETTLE, name)
        path = os.path.join(self.keep, "%s-%d-%s.png" % (self.run, len(self.shots), name))
        self.add("screenshot", path, name)
        self.shots.append((name, path))
        self.last = picture

    def button(self, name):
        self.add("button", {"id": name, "hold": "200ms"})

    def repl(self, *lines):
        """Stops the shell with Ctrl-C and runs Python lines. The last one
        prints DONE, spelled so that the echo of the typing does not match."""
        self.add("console", "\x03")
        self.console(">>> ")
        for line in lines + ("print('smoke-' + 'done')",):
            self.add("console", line + "\r")
            self.add("wait", "200ms")


def variants(screens, name):
    """The frames of a screen: name, and name.1, name.2 and so on."""
    return [screens[name]] + [screens[k] for k in sorted(screens) if k.startswith(name + ".")]


def build_script(run, screens, keep, fault=None):
    s = Script(run, screens, keep)
    storage = "import zeniba_storage as t, zeniba_settings as s, os"
    if run == "first":
        s.console("launcher: 1 packages")
        s.screen("launcher")
        s.button("a")
        s.screen("clock-unset")
        s.button("home")
        s.screen("launcher-home")
        s.repl(storage, "print('private', t.private_state())", "print('saved', s.save(None, None))",
               "f = open('/smoke.txt', 'w'); f.write('kept-7391'); f.close()")
    elif run == "reset":
        s.console("launcher: 1 packages")
        s.add("console", "\x03")
        s.console(">>> ")
        # The panel keeps its picture over the reset, and the console line comes
        # before the drawing. So the old picture must not be the launcher.
        s.add("console", "import _zeniba_board as b; b.fill(0, 0, 160, 120, 0xF800); b.present()\r")
        s.screen("red")
        if fault == "no-reset":  # the line of the launcher, and nothing drawn
            s.add("console", "print('launcher: ' + '1 packages')\r")
        else:
            s.add("console", "import machine; machine.reset()\r")
        # As at a boot, wait for pixels that are not black: the panel is black
        # before the shell draws.
        s.last = [0] * (WIDTH * HEIGHT)
        s.console("launcher: 1 packages")
        s.screen("launcher")
        s.repl("print('after reset')")
    elif run == "second":
        s.console("launcher: 1 packages")
        s.screen("launcher")
        # A name, saved after the screenshot: recovery reads it back, and
        # starts no saved app.
        s.repl(storage, "print('private', t.private_state())", "print('marker', open('/smoke.txt').read())",
               "print('saved', s.save(None, 'smoke-worker'))")
    elif run == "save":
        s.console("launcher: 2 packages")
        s.repl(storage, "print('private', t.private_state())", "print('saved', s.save('citizen', 'ctf'))")
    elif run == "pair-save":
        s.console("launcher: 2 packages")
        s.repl(storage, "print('private', t.private_state())", "print('saved', s.save('citizen', 'ctf'))")
    elif run == "pair-boot":
        # Both apps are compiled here, one on each core.
        s.console("worker CTF Controls spawned")
        s.console("foreground Model Citizens launched")
        # The network service has started. Wait for this line before the card:
        # it can come first, and a wait sees only what is printed after it.
        s.console("Wi-Fi stays off")
        s.screen("name")
        asked = ("print('worker phase', z.phase(1), 'instance', z.occupant(1), 'starts', z.stats()['launches'][1],"
                 " 'stops', z.stats()['stops'][1])",
                 "print('worker has zeniba_net', 'zeniba_net' in (z.modules(1) or ()))", "print('still here')")
        if fault == "no-handover":
            # Without the shell's loop nothing polls the network service. The
            # worker still loads, but nobody gives it the network object.
            s.repl("import _zeniba as z, time; t = time.ticks_ms()",
                   "exec('while z.phase(1) == 1 and time.ticks_diff(time.ticks_ms(), t) < 10000: z.run(5)')", *asked)
            return s
        # No console line says that a worker has loaded. The Processes page
        # does: it must show "running"; if it still shows "starting", the run
        # waits, and the page follows by itself.
        # HOME comes while the worker still loads, so the shell reads the
        # packages on core 0 and the loader reads on core 1: README.md, "HOME
        # while a worker loads". At this PSRAM delay it passed without the file
        # system lock as well.
        s.button("home")  # holds Citizen, so Ctrl-C cannot land in it
        s.screen("pair-launcher")
        s.button("down")
        s.add("wait", "1s")
        s.button("down")
        s.screen("pair-launcher-processes")
        s.button("a")
        s.screen("pair-processes", unlike="pair-processes-starting")
        # The shell polls the network service every few milliseconds. The first
        # poll with the worker running opens the hand-over, and the worker's
        # dispatcher on core 1 then installs the object. Both are long done when
        # the shell has drawn its answer to another press.
        s.button("down")
        s.screen("pair-processes-worker")
        s.repl("import _zeniba as z", *asked)
    elif run == "boot":
        # Both apps are compiled here, one on each core.
        s.console("worker CTF Controls spawned")
        s.console("foreground Model Citizens launched")
        # The worker has compiled its modules and has its store.
        s.console("ctfstore: zeniba_ctfstore handed")
        s.screen("name")
        s.button("b")
        s.screen("games")
        s.button("up")
        s.add("wait", "1s")
        s.button("up")
        s.screen("games-ctf")
        s.button("b")
        s.screen("ctf-off")  # the worker's answer: no game yet
        s.button("home")
        s.add("wait", "2s")
        s.button("down")
        s.screen("launcher-controls")  # CTF Controls is selected
        s.button("a")
        s.screen("controls")
        s.button("up")
        s.add("wait", "1s")
        s.button("up")
        s.screen("controls-rounds")  # "Rounds ok 6 of 6", from the worker
        s.repl("print('still here')")
    else:
        s.add("press", "c")
        s.console("recovery gesture (C held)")
        s.screen("recovery")
        s.add("release", "c")
        s.repl(storage, "print('private', t.private_state())", "print('kept', s.load())",
               "print('apps', os.listdir('/system/apps'))")
    return s


# The extensions each image attaches on a normal boot: the shell's EXTENSIONS and
# the settings pages that zeniba_prefs adds (experiment/candidate/default.nix,
# modules and libs). The native image drops zeniba_netapi, which its native
# facade replaces (replacedFrozen in experiment/netnative/default.nix). The
# shell skips an absent module without a word, so each line is required, and an
# unlisted one fails too, so that dropping it later is noticed.
_PAGES = ("procman", "prefs", "files", "power", "display", "wifi_page", "power_page", "time_page", "profile",
          "system")
EXTENSIONS = {"v1-candidate": _PAGES + ("netapi",), "netnative": _PAGES, "ctf": _PAGES + ("ctfstore", "mailbox")}


def expected(image, run, fault=None):
    """What the firmware must have printed in this run."""
    attached = ["extension zeniba_%s attached" % n for n in EXTENSIONS[image]]
    if run == "save":
        return attached + ["boot selection foreground=None worker=None (default, no saved selection)",
                           "private ('formatted', 'partition was erased')", "saved {"]
    if run == "pair-save":
        return attached + ["boot selection foreground=None worker=None (default, no saved selection)",
                           "private ('formatted', 'partition was erased')", "saved {"]
    if run == "pair-boot":
        return attached + ["boot selection foreground='citizen' worker='ctf' (saved)",
                           "worker CTF Controls spawned", "foreground Model Citizens launched",
                           "still here"] + ([] if fault == "no-handover" else ["procman: Home gen="])
    if run == "boot":
        return attached + ["boot selection foreground='citizen' worker='ctf' (saved)",
                           "worker CTF Controls spawned", "foreground Model Citizens launched", "still here"]
    return {
        "reset": attached + ["boot selection foreground=None worker=None (saved)", "after reset"],
        "first": attached + ["boot selection foreground=None worker=None (default, no saved selection)",
                             "private ('formatted', 'partition was erased')", "saved {"],
        "second": attached + ["boot selection foreground=None worker=None (saved)", "private ('mounted', '')",
                              "marker kept-7391", "saved {"],
        "recovery": ["private ('mounted', '')", "'source': 'saved'", "'worker': 'smoke-worker'", "apps ['clock']"],
    }[run]


def worker_running(log):
    """The worker that the shell spawned has loaded, is the one that runs, was
    started once and never stopped, and has its network object. What Citizen
    did when Ctrl-C came does not count."""
    spawned = re.findall(r"worker CTF Controls spawned as instance (\d+)", log)
    state = re.findall(r"^worker phase (\d) instance (\d+) starts (\d+) stops (\d+)$", log, re.M)
    out = []
    if len(spawned) != 1 or state != [("2", spawned[0], "1", "0")]:
        out.append("the worker is not running: spawned as instance %r, (phase, instance, starts, stops) at the"
                   " prompt %r, expected phase 2, one start and no stop" % (spawned, state))
    if re.findall(r"^worker has zeniba_net (\w+)$", log, re.M) != ["True"]:
        out.append("the worker did not get its network object, zeniba_net")
    return out


# What no run may print.
FORBIDDEN = ["failed to import", "attach() raised"]
# Nor may a run of the CTF image, or of the two apps (pair-*), print these: an app or the worker failed.
FORBIDDEN_CTF = ["failed to start", "raised: ", "Traceback", "MemoryError"]
# What our own Ctrl-C prints, if the shell was in a call when it came.
INTERRUPTED = re.compile(r"^Traceback \(most recent call last\):\n(  .*\n)*KeyboardInterrupt:.*$", re.M)


# The first line of a crash report of the emulator, a Go program. It can follow
# console text on the same line, such as the Python prompt.
CRASH = re.compile(r"(panic:|fatal error:|unexpected fault|runtime: |.*SIG[A-Z]+: |\[signal )")


def failed_step(log):
    """The 0-based index of the script step that failed, or None."""
    m = re.search(r" step=(\d+) steps=", log)
    return int(m.group(1)) if m else None


def tail(log, lines=30):
    """The last console lines, without the emulator's closing figures. After a
    crash, the lines before the report and the start of it."""
    skip = ('msg="run finished"', "msg=core", "msg=runtime", "msg=lcd")
    kept = [x for x in log.splitlines() if not any(s in x for s in skip)]
    at = next((i for i, x in enumerate(kept) if CRASH.match(x)), len(kept))
    return "\n".join("    " + line for line in kept[:at][-lines:] + kept[at:at + 10])


def regular(path):
    """Whether path is a plain file. The emulator can write to the folder, so it
    could have left a symlink or a pipe there."""
    return os.path.isfile(path) and not os.path.islink(path)


def compare(name, screens, png):
    """A failure text for the picture in the file png, or None."""
    if not regular(png):
        return "screen %s: the emulator wrote no picture" % name
    found = read_png(png)
    if any(difference(f, found) is None for f in variants(screens, name)):
        return None
    d = difference(screens[name], found)
    if d is None:
        return None
    count, box = d
    return ("screen %s differs from the reference in %d pixels, bounding box x %d..%d, y %d..%d\n%s"
            % (name, count, box[0], box[2] - 1, box[1], box[3] - 1, text_view(screens[name], found, box)))


def sandbox(bwrap, keep):
    """The command prefix that runs the emulator, third-party code, without
    network. Of the host's files it sees only the Nix store and the folder
    keep: a read-only bind of more would still let it connect to Unix sockets.
    Empty without bwrap, as in the Nix build, which is a sandbox itself."""
    if not bwrap:
        return []
    return [bwrap, "--unshare-all", "--die-with-parent", "--new-session", "--clearenv", "--ro-bind", "/nix/store",
            "/nix/store", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "--bind", keep, keep]


def flash_faults(log):
    """The lines of the emulator's -flash-busy report."""
    # What the badge printed can share a line with the report, in front of it.
    return [line[max(line.find("time="), 0):] for line in log.splitlines()
            if 'msg="flash access during erase or program"' in line]


def play(a, s, flash, latency, seconds, boots=1, busy=False):
    """Runs the Script s on the flash file. Returns (failure texts, log, wall
    seconds, virtual seconds): the exit code, the number of boots and the
    screens are checked here, what the console must say by the caller."""
    run, screens, keep = s.run, s.screens, s.keep
    board = os.path.join(keep, run + ".yaml")
    last = os.path.join(keep, run + "-final.png")
    summary = os.path.join(keep, run + ".json")
    # A file left by an earlier run must not stand in for one of this run. The
    # emulator can write to this folder, so a path here may be a symlink it
    # planted: remove it and create the file anew, never write through it.
    for path in [board, last, summary] + [png for _, png in s.shots]:
        if os.path.lexists(path):
            os.remove(path)
    with open(a.board) as f:
        text = f.read().rstrip("\n")
    if latency:
        plain = "psram: { size_mb: 8, cs: 8 }"
        if plain not in text:
            raise ValueError("%s: no line %r to add the PSRAM delay to" % (a.board, plain))
        text = text.replace(plain, "psram: { size_mb: 8, cs: 8, latency: %d }" % latency)
    with open(board, "x") as f:
        # JSON is YAML. The scenario belongs to the last board in the file.
        f.write("%s\n    scenarios: %s\n" % (text, json.dumps([{"name": "smoke", "steps": s.steps}])))
    command = sandbox(a.sandbox, keep) + [a.emulator, "-boards", board, "-board", "tufty", "-flash", flash, "-scenario", "smoke",
               "-seconds", str(seconds), "-expect", DONE, "-stop-on-expect", "-lcd-png", last,
               "-summary-file", summary, "-wall-timeout", "600s", "-log-format", "text"]
    if busy:
        command += ["-flash-busy", FLASH_BUSY]
    start = time.monotonic()
    # No stdin: through an inherited one the emulator could use the terminal.
    p = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    wall = time.monotonic() - start
    log = p.stdout.decode(errors="replace").replace("\r", "")
    figures = {}
    if regular(summary):
        with open(summary) as f:
            figures = json.load(f)
    virtual = figures["cycles"] / CLOCK_HZ if "cycles" in figures else None
    failures = flash_faults(log)
    if figures.get("boots") != boots:
        failures.append("the badge booted %s times in this run, expected %s"
                        % (figures.get("boots", "an unknown number of"), "once" if boots == 1 else boots))
    stopped_at = None
    if p.returncode:
        failures.append("the emulator exited with code %d: %s" % (p.returncode, EXITS.get(p.returncode, "error")))
        for line in log.splitlines():
            if "scenario failed" in line or "scenario incomplete" in line:
                failures.append(line)
        step = failed_step(log)
        if step is not None and step < len(s.steps):
            failures.append("waiting at step %d: %s" % (step + 1, json.dumps(s.steps[step])))
            stopped_at = s.at[step]
    elif busy:
        # Without a timed call the switch has looked at nothing.
        timed = re.search(r'msg="flash busy" erases=(\d+) programs=(\d+)', log)
        if not timed or timed.groups() == ("0", "0"):
            failures.append("the emulator timed no erase or program")
    for name, png in s.shots:
        # A run that stopped early has not taken its later screenshots.
        if not p.returncode or os.path.exists(png):
            failures.append(compare(name, screens, png))
    if stopped_at is not None:
        # The wait for this screen gave up: show what was there instead.
        failures.append(compare(stopped_at, screens, last))
    return [f for f in failures if f], log, wall, virtual


def emulate(a, run, flash, screens, keep):
    """One run of the smoke check. Returns what play() does."""
    s = build_script(run, screens, keep, a.fault)
    latency = a.pair_latency if run == "pair-boot" else 0 if run in ("save", "pair-save") else a.psram_latency
    failures, log, wall, virtual = play(a, s, flash, latency, RUN_SECONDS[run], BOOTS.get(run, 1),
                                       busy=run in SAVES)
    exit_ok = not any(f.startswith("the emulator exited") for f in failures)
    if exit_ok:
        failures += ["the console lacks %r" % t for t in expected(a.name, run, a.fault) if t not in log]
        if run == "pair-boot":
            failures += worker_running(log)
    listed = {"zeniba_%s" % n for n in EXTENSIONS[a.name]}
    attached = set(re.findall(r"^ZenibaOS: extension (\S+) attached", log, re.M))
    failures += ["the console shows 'extension %s attached', which is not listed: add it to EXTENSIONS in"
                 " tools/sim/smoke.py" % n for n in sorted(attached - listed)]
    failures += ["the console shows %r" % t for t in FORBIDDEN if t in log]
    if a.name == "ctf" or run.startswith("pair-"):
        rest = INTERRUPTED.sub("", log, count=1)
        failures += ["the console shows %r" % t for t in FORBIDDEN_CTF if t in rest]
    return [f for f in failures if f], log, wall, virtual


def scrub(text):
    """No store path may make an image part of the report's closure."""
    return re.sub(r"/nix/store/[0-9a-z]{32}-", "/nix/store/...-", text)


def keep_folder(wanted, who="sim-smoke", what="the folder to keep"):
    """A folder that the emulator may write to, created if needed."""
    # The real path: the sandbox has no symlinks of the host.
    keep = os.path.realpath(wanted or tempfile.mkdtemp(prefix="smoke-"))
    home = os.path.realpath(os.path.expanduser("~"))
    if os.path.commonpath([keep, home]) == keep:
        sys.exit("%s: cannot use %s as %s: the emulator could write to your home folder" % (who, wanted, what))
    try:
        os.makedirs(keep, exist_ok=True)
    except OSError as e:
        sys.exit("%s: cannot use %s as %s: %s" % (who, wanted, what, e.strerror))
    if not os.access(keep, os.W_OK):
        sys.exit("%s: cannot use %s as %s: it is not writable" % (who, wanted, what))
    return keep


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--name", required=True, choices=sorted(EXTENSIONS), help="the image")
    p.add_argument("--emulator", required=True)
    p.add_argument("--board", required=True, help="tufty.yaml")
    p.add_argument("--uf2", required=True)
    p.add_argument("--apps", required=True)
    p.add_argument("--layout", required=True)
    p.add_argument("--psram-latency", type=int, default=0, help="delay of the PSRAM, a board setting of the emulator")
    p.add_argument("--pair-apps", help="apps folder with citizen and ctf, for the pair-* runs")
    p.add_argument("--pair-screens", action="append", default=[],
                   help="folder with screens of the pair-boot run; may be given again")
    p.add_argument("--pair-latency", type=int, default=0, help="PSRAM delay of the pair-boot run")
    p.add_argument("--screens", required=True, help="folder with the expected .ppm files")
    p.add_argument("--reproduce", required=True, help="command that runs this again, for the failure text")
    p.add_argument("--report", help="folder for report.txt and the console logs")
    p.add_argument("--keep", help="keep the flash file and every screenshot in this folder")
    p.add_argument("--sandbox", metavar="BWRAP", help="run the emulator in this bubblewrap")
    p.add_argument("--fault", choices=("wrong-reference", "no-public", "fresh-second-boot", "no-handover",
                                       "no-reset"),
                   help="break something on purpose, to see the check fail")
    a = p.parse_args(argv)

    start = time.monotonic()
    screens = {f[:-4]: read_ppm(os.path.join(a.screens, f)) for f in os.listdir(a.screens) if f.endswith(".ppm")}
    if a.pair_apps:
        # The CTF image's folder has other screens too. Only Citizen's name card counts here.
        screens.update({f[:-4]: read_ppm(os.path.join(d, f)) for d in a.pair_screens for f in os.listdir(d)
                        if re.fullmatch(r"(name(\.\d+)?|pair-.*)\.ppm", f)})
    screens["red"] = [0xF800] * (WIDTH * HEIGHT)  # drawn by the reset run itself
    if a.fault == "wrong-reference":
        # A few pixels of one screen, away from the points waited for.
        wrong = "clock-unset" if "clock-unset" in screens else "controls"
        screens[wrong] = list(screens[wrong])
        for y in range(2, 6):
            screens[wrong][y * WIDTH + 300:y * WIDTH + 304] = [0xF800] * 4
    keep = keep_folder(a.keep)
    if a.report:
        os.makedirs(a.report, exist_ok=True)
    if a.sandbox:
        probe = subprocess.run(sandbox(a.sandbox, keep) + [sys.executable, "-c", "pass"], stdin=subprocess.DEVNULL,
                               capture_output=True, text=True)
        if probe.returncode:
            sys.exit("sim-smoke: cannot start the sandbox, so the emulator is not run. Unprivileged user namespaces"
                     " may be disabled.\n" + probe.stderr.strip())
    flash = os.path.join(keep, "flash.bin")

    def fresh(apps=a.apps):
        mkflash.build(a.uf2, flash, apps=apps, layout=a.layout)
        if a.fault == "no-public":
            _, defs = mkflash.read_layout(a.layout)
            with open(flash, "r+b") as f:
                f.seek(defs["ZF_PUBLIC_OFFSET"])
                f.write(b"\xff" * defs["ZF_PUBLIC_BYTES"])

    report = ["tufty2350-sim-smoke: %s" % a.name]
    failed = False
    fresh()
    runs = RUNS.get(a.name, ALL_RUNS)
    if a.pair_apps:
        runs += ("pair-save", "pair-boot")
    for run in runs:
        if run == "pair-save":
            fresh(a.pair_apps)
        if run in ("second", "boot") and a.fault == "fresh-second-boot":
            fresh()
        failures, log, wall, virtual = emulate(a, run, flash, screens, keep)
        line = "%-9s %s  wall %.1f s, virtual %s" % (
            run, "FAIL" if failures else "ok  ", wall, "unknown" if virtual is None else "%.1f s" % virtual)
        report.append(line)
        print(line, flush=True)
        if a.report:
            with open(os.path.join(a.report, run + ".log"), "w") as f:
                f.write(scrub(log[-200_000:]))
        if failures:
            failed = True
            text = "\n".join(failures + ["last console lines:", tail(log), "reproduce with:",
                                         "    " + a.reproduce])
            report.append(text)
            print(scrub(text), flush=True)
            break  # the next run builds on this one
    report.append("total %.1f s wall" % (time.monotonic() - start))
    report.append("result: %s" % ("FAIL" if failed else "ok"))
    print("\n".join(report[-2:]))
    if a.report:
        with open(os.path.join(a.report, "report.txt"), "w") as f:
            f.write(scrub("\n".join(report) + "\n"))
    if not a.keep:
        shutil.rmtree(keep, ignore_errors=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

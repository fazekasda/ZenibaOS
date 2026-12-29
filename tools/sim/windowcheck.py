#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The goal of emulator task E08, with a real window and real key events: under
Xvfb, badgesim.py (the program of `nix run .#sim`) runs a firmware image, and
xdotool presses keys. What the window shows is compared with the screens that
smoke_screens.py draws with the shell of that image.

  A            the launcher's first row, the clock
  H            back to the launcher
  hold C, R    the recovery screen: C held at reset
  close        the window goes, and the badge saves its flash and ends

Before the window closes, a marker is written on the badge over USB serial.
The flash file must hold it afterwards, and not before.

With --fault one thing is broken on purpose, and the run must fail (FAULTS).

It waits for pixels and console text. The only times in it are limits that end a
failing run. See README.md, "The window".
"""

import argparse
import ctypes
import os
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import traceback

import smoke
import usbcheck
import window

HERE = os.path.dirname(os.path.abspath(__file__))
MARKER = b"window-check-7391"
# A first boot takes up to about 100 s on a CI runner.
LIMIT = 400
# For a console line of something that the window shows already.
LINE_LIMIT = 60
# What --fault breaks.
FAULTS = {
    "wrong-key": "B is pressed in place of A in the launcher",
    "c-not-held": "R is pressed without C",
    "no-line": "the console loses the line of the recovery gesture",
    "other-reset": "the badge resets itself while C is held, in place of the RESET button",
    "other-marker": "the badge writes another marker before the window closes",
}


class Failure(Exception):
    pass


def check(truth, text):
    if not truth:
        raise Failure(text)


def read_xwd(path, x, y, width, height):
    """A rectangle of the screen in Xvfb's framebuffer file, as RGB565."""
    with open(path, "rb") as f:
        data = f.read()
    header_size, = struct.unpack_from(">I", data)
    order = ">" if header_size < 0x10000 else "<"
    fields = struct.unpack_from(order + "25I", data)
    header_size, bits, line, colors = fields[0], fields[11], fields[12], fields[19]
    check(bits == 32, "the framebuffer has %d bits a pixel" % bits)
    start = header_size + colors * 12
    out = []
    for row in range(y, y + height):
        at = start + row * line + x * 4
        for b, g, r in (data[i:i + 3] for i in range(at, at + width * 4, 4)):
            out.append((r >> 3) << 11 | (g >> 2) << 5 | b >> 3)
    return out


class _Message(ctypes.Structure):
    """XClientMessageEvent, padded to the size of XEvent."""

    _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong), ("send_event", ctypes.c_int),
                ("display", ctypes.c_void_p), ("window", ctypes.c_ulong), ("message_type", ctypes.c_ulong),
                ("format", ctypes.c_int), ("data", ctypes.c_long * 5), ("pad", ctypes.c_long * 16)]


def request_close(libx11, display, window_id):
    """What a window manager sends when its close button is pressed. There is
    none here, and xdotool sends nothing that does this without one."""
    x = ctypes.CDLL(libx11)
    x.XOpenDisplay.restype = ctypes.c_void_p
    x.XInternAtom.restype = ctypes.c_ulong
    x.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    x.XSendEvent.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_long, ctypes.c_void_p]
    x.XFlush.argtypes = x.XCloseDisplay.argtypes = [ctypes.c_void_p]
    d = x.XOpenDisplay(display.encode())
    check(d, "cannot open the display")
    message = _Message(type=33, send_event=1, display=d, window=window_id,  # ClientMessage
                       message_type=x.XInternAtom(d, b"WM_PROTOCOLS", 0), format=32)
    message.data[0] = x.XInternAtom(d, b"WM_DELETE_WINDOW", 0)
    x.XSendEvent(d, window_id, 0, 0, ctypes.byref(message))
    x.XFlush(d)
    x.XCloseDisplay(d)


class Desktop:
    """An X server of its own, with no window manager."""

    def __init__(self, a, work):
        self.xdotool, self.xwininfo, self.libx11 = a.xdotool, a.xwininfo, a.libx11
        self.frame_file = os.path.join(work, "Xvfb_screen0")
        self.window = None
        read, write = os.pipe()
        with open(os.path.join(work, "xvfb.log"), "wb") as log:
            # Without -noreset the server resets each time its last client leaves,
            # as every xwininfo does while there is no window, and a window that
            # connects during a reset is refused.
            self.server = subprocess.Popen(
                [a.xvfb, "-displayfd", str(write), "-screen", "0", "1280x1024x24", "-fbdir", work,
                 "-nolisten", "tcp", "-noreset"], pass_fds=(write,), stdin=subprocess.DEVNULL, stdout=log,
                stderr=subprocess.STDOUT)
        os.close(write)
        with os.fdopen(read) as f:
            number = f.readline().strip()  # the server writes it when it is ready
        check(number.isdigit(), "Xvfb did not start")
        self.env = dict(os.environ, DISPLAY=":" + number)
        self.env.pop("WAYLAND_DISPLAY", None)
        self.env.pop("XAUTHORITY", None)

    def do(self, *command):
        p = subprocess.run([self.xdotool, *command], env=self.env, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=60)
        check(p.returncode == 0, "xdotool %s failed: %s" % (command[0], p.stderr.strip()))
        return p.stdout

    def find(self):
        """The badge's window, its place and size. None while there is none."""
        p = subprocess.run([self.xwininfo, "-root", "-tree"], env=self.env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=60)
        found = re.search(r'(0x[0-9a-f]+) "ZenibaOS sim - .*?  (\d+)x(\d+)\+-?\d+\+-?\d+  \+(-?\d+)\+(-?\d+)',
                          p.stdout)
        if found is None:
            return None
        width, height, x, y = (int(v) for v in found.groups()[1:])
        if self.window != found.group(1):
            self.window = found.group(1)
            # Without a window manager the pointer decides where keys go, and
            # Xvfb draws it into the picture: it is put in the margin.
            self.do("mousemove", str(x + 2), str(y + height - 3))
        return x, y, width, height

    def close_window(self):
        request_close(self.libx11, self.env["DISPLAY"], int(self.window, 16))

    def shown(self):
        """The badge's picture as the window shows it, one value for each of the
        badge's pixels. Every pixel of the scaled block must be that one."""
        place = self.find()
        if place is None:
            return None
        x, y, width, height = place
        scale, left, top = window.layout(smoke.WIDTH, smoke.HEIGHT, width, height)
        big = read_xwd(self.frame_file, x + left, y + top, smoke.WIDTH * scale, smoke.HEIGHT * scale)
        row = smoke.WIDTH * scale
        small = [big[j * scale * row + i * scale] for j in range(smoke.HEIGHT) for i in range(smoke.WIDTH)]
        for j in range(smoke.HEIGHT * scale):
            line = big[j * row:(j + 1) * row]
            if line != [small[j // scale * smoke.WIDTH + i // scale] for i in range(row)]:
                return None  # not sharp whole pixels, or a half drawn window
        return small

    def close(self):
        self.server.terminate()
        self.server.wait(30)


def emulate(a, work, desktop, screens, say):
    state, console = os.path.join(work, "state"), os.path.join(work, "console.log")
    command = [sys.executable, os.path.join(HERE, "badgesim.py"), "--emulator", a.emulator, "--board", a.board,
               "--layout", a.layout, "--image", a.uf2, "--apps", a.apps, "--state", state,
               "--window-python", a.window_python]
    if a.sandbox:
        command += ["--bwrap", a.sandbox]
    with open(console, "wb") as log:
        p = subprocess.Popen(command, env=desktop.env, stdin=subprocess.DEVNULL, stdout=log,
                             stderr=subprocess.STDOUT, start_new_session=True)

    def wait_for(name):
        start, found = time.monotonic(), None
        while True:
            check(p.poll() is None, "badgesim ended with code %s while waiting for the screen %s" % (p.returncode, name))
            check(not printed(b"the window failed"), "the window failed while waiting for the screen %s" % name)
            found = desktop.shown()
            if found is not None and any(smoke.difference(f, found) is None for f in smoke.variants(screens, name)):
                break
            if time.monotonic() - start > LIMIT:
                check(found is not None, "no window, or no sharp picture in it (a dark screen shows a text)")
                count, box = smoke.difference(screens[name], found)
                raise Failure("the window does not show %s, %d pixels differ\n%s"
                              % (name, count, smoke.text_view(screens[name], found, box)))
            time.sleep(0.1)
        say("window shows %s after %.1f s" % (name, time.monotonic() - start))

    def printed(text):
        with open(console, "rb") as f:
            data = f.read()
        if a.fault == "no-line":
            data = data.replace(b"recovery gesture", b"")
        return text in data

    def wait_printed(text, failure):
        """The console and the window are two ways out of the emulator: a line
        can come after the picture that belongs to it."""
        end = time.monotonic() + LINE_LIMIT
        while not printed(text):
            check(p.poll() is None, "badgesim ended with code %s while waiting for %r" % (p.returncode, text))
            check(time.monotonic() < end, failure)
            time.sleep(0.1)

    try:
        wait_for("launcher")
        desktop.do("key", "b" if a.fault == "wrong-key" else "a")
        wait_for("clock-unset")
        desktop.do("key", "h")
        wait_for("launcher-home")
        if a.fault != "c-not-held":
            desktop.do("keydown", "c")
        if a.fault == "other-reset":
            usbcheck.mpremote(a, usbcheck.port_path(state + ".usb", console), "exec", "--no-follow",
                              "import machine; machine.reset()")
        else:
            desktop.do("key", "r")
        wait_for("recovery")
        desktop.do("keyup", "c")
        wait_printed(b"recovery gesture (C held)", "no recovery gesture in the console")
        wait_printed(b"reason=run", "the reset was not from the RESET button")
        say("C held over R: recovery")
        flash = os.path.join(state, "flash.bin")
        # Something that only the save at the end can put into the flash file.
        usbcheck.mpremote(a, usbcheck.port_path(state + ".usb", console), "exec",
                          "with open('/marker.txt', 'w') as f:\n    f.write('window-check-' + '%s')"
                          % ("0000" if a.fault == "other-marker" else "7391"))
        with open(flash, "rb") as f:
            check(MARKER not in f.read(), "the marker was saved before the window closed")
        check(not printed(b"the window failed"), "the window failed before it was closed")
        desktop.close_window()
        check(p.wait(120) == 0, "badgesim ended with code %d after the window closed" % p.returncode)
        check(printed(b"state saved in"), "no message that the state was saved")
        with open(flash, "rb") as f:
            check(MARKER in f.read(), "the flash file does not hold what the badge saved last")
        say("closing the window saved the flash file and ended the badge")
    finally:
        if p.poll() is None:
            p.send_signal(signal.SIGINT)
            try:
                p.wait(60)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--emulator", required=True)
    p.add_argument("--board", required=True, help="tufty.yaml")
    p.add_argument("--uf2", required=True)
    p.add_argument("--apps", required=True)
    p.add_argument("--layout", required=True)
    p.add_argument("--screens", required=True, help="folder with the expected .ppm files")
    p.add_argument("--mpremote", required=True)
    p.add_argument("--window-python", required=True, help="a Python with pygame")
    p.add_argument("--xvfb", required=True)
    p.add_argument("--xdotool", required=True)
    p.add_argument("--xwininfo", required=True)
    p.add_argument("--libx11", required=True, help="libX11.so")
    p.add_argument("--sandbox", metavar="BWRAP", help="run the emulator in this bubblewrap")
    p.add_argument("--fault", choices=sorted(FAULTS), help="break one thing on purpose: the run must fail")
    p.add_argument("--report", help="folder for report.txt and the console log")
    a = p.parse_args(argv)

    start = time.monotonic()
    report = ["tufty2350-sim-window"]
    if a.fault:
        report.append("planted fault: " + FAULTS[a.fault])

    def say(line):
        report.append(line)
        print(line, flush=True)

    screens = {f[:-4]: smoke.read_ppm(os.path.join(a.screens, f)) for f in os.listdir(a.screens) if f.endswith(".ppm")}
    work = os.path.realpath(tempfile.mkdtemp(prefix="window-"))
    failed, desktop = True, None
    try:
        desktop = Desktop(a, work)
        emulate(a, work, desktop, screens, say)
        failed = False
    except Exception as e:  # every failure shows the console
        if not isinstance(e, Failure):
            traceback.print_exc()
        say("FAIL: %s: %s" % (type(e).__name__, e))
        console = os.path.join(work, "console.log")
        if smoke.regular(console):
            with open(console, "rb") as f:
                say("last console lines:\n" + smoke.tail(f.read()[-20000:].decode(errors="replace")))
    finally:
        if desktop is not None:
            desktop.close()
        say("total %.1f s wall" % (time.monotonic() - start))
        say("result: %s" % ("FAIL" if failed else "ok"))
        if a.report:
            os.makedirs(a.report, exist_ok=True)
            with open(os.path.join(a.report, "report.txt"), "w") as f:
                f.write(smoke.scrub("\n".join(report) + "\n"))
        shutil.rmtree(work, ignore_errors=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

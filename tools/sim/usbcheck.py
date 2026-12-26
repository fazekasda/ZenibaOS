#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Runs one firmware image with badgesim.py, the program of `nix run .#sim`, and
uses the badge's USB serial port as a developer would (emulator task E07). See
README.md, "USB serial".

  mpremote   exec, and cp to the badge and back
  transfer   random bytes from the badge and to the badge, compared by digest.
             The reader of the first is late, so the badge has to wait
  Ctrl-C     stops a program that prints without end
  hwbench    step H5.08: a reset, a new port and the boot log after it
  leave      a program that closes the port while the badge waits for it, with
             input that the badge has not taken, does not leave it stopped
  stop       Ctrl-C ends the badge while it waits for a reader

With --fault one thing is broken on purpose, and the run must fail (FAULTS).

Every path to the port is checked to be a pseudo-terminal before it is used,
so that nothing here can reach a real badge.
"""

import argparse
import hashlib
import os
import random
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback
import tty

import smoke
import usbserial

HERE = os.path.dirname(os.path.abspath(__file__))
# The shell has started. A Ctrl-C before this is lost in the boot.
BOOTED = b"ZenibaOS: launcher: 1 packages"
# What the emulator says once a write of the badge has waited 3 s for a reader.
STOPPED = b"the client does not read, so the badge is stopped"

# The programs on the badge. Each prints "ready" and then moves bytes.
SEND = """import sys, random
random.seed(7)
b = bytes(random.getrandbits(8) for i in range(4096))
print('ready')
for i in range(%d):
    sys.stdout.buffer.write(bytes([i & 255]) + b[1:])
"""
RECEIVE = """import sys, hashlib, micropython
micropython.kbd_intr(-1)
h = hashlib.sha256()
n = %d
print('ready')
while n:
    d = sys.stdin.buffer.read(min(n, 1024))
    h.update(d)
    n -= len(d)
micropython.kbd_intr(3)
print(h.digest().hex())
"""
# Ends once it has read the input that the program before left. The byte END
# from the next program says where that input ends: the port keeps the order.
END = b"e"
LEFT = """import sys
print('ready')
for i in range(6000):
    print('y' * 60)
print('usbcheck-' + 'printed')
while sys.stdin.buffer.read(1) != b'e':
    pass
print('usbcheck-' + 'drained')
"""
ENDLESS = """print('ready')
while True:
    print('x' * 60)
"""
# Goes in front of a program whose output is to stop the badge. The badge says
# the mark, and then waits quietly for one byte.
QUIET = """import sys
print('usbcheck-' + 'quiet %d')
sys.stdin.read(1)
"""


# What --fault breaks.
FAULTS = {
    "lost-input": "the badge leaves a byte of the input out",
    "nothing-sent": "the badge sends nothing, so it never waits for the reader",
    "no-ctrl-c": "the badge does not stop for Ctrl-C",
    "no-selection": "the clock is not saved before hwbench looks for it",
}


class Failure(Exception):
    pass


def check(truth, text):
    if not truth:
        raise Failure(text)


def made_port(console):
    """The terminal that the relay made last, as it said."""
    with open(console, "rb") as f:
        found = re.findall(rb"usbserial: the port is (/dev/pts/\d+)\r?\n", f.read())
    return found[-1].decode() if found else None


def port_path(link, console):
    """The terminal behind the link, checked to be the one the relay made: a
    link left by a killed run could lead to somebody else's terminal."""
    end = time.monotonic() + 10
    while True:
        real = os.path.realpath(link)
        if real == made_port(console):
            return usbserial.check_port(real)
        check(time.monotonic() < end, "%s leads to %s, not to the port the relay made" % (link, real))
        time.sleep(0.1)


class Port:
    """The badge's raw REPL, on the port itself."""

    def __init__(self, path):
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        tty.setraw(self.fd)
        self.got = bytearray()

    def close(self):
        os.close(self.fd)

    def write(self, data, limit=300):
        end = time.monotonic() + limit
        rest = memoryview(data)
        while rest:
            check(select.select([], [self.fd], [], max(0, end - time.monotonic()))[1],
                  "the badge takes no input, %d bytes left" % len(rest))
            rest = rest[os.write(self.fd, rest):]

    def read(self, done, what, limit=300):
        """Reads until done(bytes) is true and returns the bytes."""
        end = time.monotonic() + limit
        while not done(self.got):
            # Output without an end would always be ready to read.
            check(time.monotonic() < end and select.select([self.fd], [], [], max(0, end - time.monotonic()))[0],
                  "no %s after %d bytes, the last: %r" % (what, len(self.got), bytes(self.got[-200:])))
            self.got += os.read(self.fd, 65536)
        return bytes(self.got)

    def until(self, mark, what, limit=300):
        """Reads up to and including mark, and keeps what follows."""
        at = self.read(lambda got: mark in got, what, limit).index(mark) + len(mark)
        head = bytes(self.got[:at])
        del self.got[:at]
        return head

    def start(self, code, mark=b"ready\r\n"):
        """Runs code in the raw REPL, up to its "ready" or another mark."""
        self.write(b"\r\x03\x03\x01")
        self.until(b"raw REPL; CTRL-B to exit\r\n>", "raw REPL")
        self.write(code.encode() + b"\x04")
        self.until(mark, "start of the program")


def said(console, text):
    """How often the console has text."""
    with open(console, "rb") as f:
        return f.read().count(text)


def stop_badge(port, code, console, limit=60):
    """Runs code and reads nothing of its output, until the emulator says that
    the badge is stopped. The next read gives the output from its "ready".

    The emulator says it once for each write that waits, and a write from before
    can still wait when a program opens the port. So the badge first says a mark
    and gets quiet, and all its output up to there is read here. Only then does
    code run. The console has the emulator's messages and the badge's output in
    one order, so a message behind the "ready" is about output of code."""
    number = said(console, b"usbcheck-quiet ")
    mark = b"usbcheck-quiet %d" % number
    port.start(QUIET % number + code, mark + b"\r\n")
    port.write(b"g")
    end = time.monotonic() + limit
    while True:
        with open(console, "rb") as f:
            if STOPPED in f.read().partition(mark)[2].partition(b"ready")[2]:
                return
        check(time.monotonic() < end, "no message that the badge is stopped, in %d s without a read" % limit)
        time.sleep(0.1)


def take_leftovers(port):
    """Lets the program LEFT read what waits in front of us and end, so that
    none of it reaches the prompt."""
    port.write(END)
    port.until(b"usbcheck-drained", "answer to the end of the input that was left")


def from_badge(path, size, console, fault=None):
    """Returns the seconds of a transfer from the badge, without the stall."""
    port = Port(path)
    try:
        stop_badge(port, SEND % (0 if fault == "nothing-sent" else size // 4096), console)
        start = time.monotonic()
        port.until(b"ready\r\n", "start of the program")
        port.read(lambda got: len(got) >= size, "data", 600)
        seconds = time.monotonic() - start
        data = bytes(port.got[:size])
        del port.got[:size]
        rest = port.until(b"\x04\x04>", "end of the program")
        check(rest == b"\x04\x04>", "the badge reported %r" % rest)
        first = data[:4096]
        check(first[0] == 0 and len(set(first)) == 256, "the first block is not random bytes")
        want = b"".join(bytes([i & 255]) + first[1:] for i in range(size // 4096))
        check(hashlib.sha256(data).digest() == hashlib.sha256(want).digest(), "the data from the badge differs")
        port.write(b"\x02")
        return seconds
    finally:
        port.close()


def to_badge(path, data, fault=None):
    port = Port(path)
    try:
        program = RECEIVE % len(data)
        if fault == "lost-input":
            program = program.replace("h.update(d)", "h.update(d[1:] if n == len(d) else d)")
        port.start(program)
        start = time.monotonic()
        port.write(data, 600)
        reply = port.until(b"\x04\x04>", "digest")
        seconds = time.monotonic() - start
        check(hashlib.sha256(data).hexdigest().encode() in reply, "the data to the badge differs: %r" % reply)
        port.write(b"\x02")
        return seconds
    finally:
        port.close()


def interrupt(path, fault=None):
    port = Port(path)
    try:
        port.start("import micropython\nmicropython.kbd_intr(-1)\n" + ENDLESS if fault == "no-ctrl-c" else ENDLESS)
        port.read(lambda got: len(got) > 100_000, "output")
        port.write(b"\x03")
        port.until(b"KeyboardInterrupt", "KeyboardInterrupt after Ctrl-C", 120)
        port.write(b"\x02")
    finally:
        port.close()


def mpremote(a, path, *command, limit=300):
    """Runs mpremote on the emulator's port, always by the terminal's path."""
    p = subprocess.run([a.mpremote, "connect", path, *command], stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=limit)
    check(p.returncode == 0, "mpremote %s failed with %d:\n%s"
          % (command[0], p.returncode, (p.stdout + p.stderr).decode(errors="replace")[-2000:]))
    return p.stdout.decode(errors="replace")


def copy(a, link, work, say):
    source, back = os.path.join(work, "source.bin"), os.path.join(work, "back.bin")
    data = random.Random(11).randbytes(a.cp_size)
    with open(source, "wb") as f:
        f.write(data)
    for name, command in (("to the badge", ("cp", source, ":" + a.cp_target)),
                          ("from the badge", ("cp", ":" + a.cp_target, back))):
        start = time.monotonic()
        mpremote(a, port_path(link, os.path.join(work, "console.log")), *command, limit=900)
        say("mpremote cp %s: %d bytes in %.1f s" % (name, a.cp_size, time.monotonic() - start))
    with open(back, "rb") as f:
        check(f.read() == data, "the file that came back from the badge differs")


def hwbench(a, link, work, say):
    console = os.path.join(work, "console.log")
    session, bench = os.path.join(work, "s"), os.path.join(work, "b")
    os.mkdir(bench, 0o700)
    env = dict(os.environ, HWBENCH_SESSION=session, BENCH=bench, PYTHONDONTWRITEBYTECODE="1")

    def run(*command):
        # Longer than all limits of the step together, so that hwbench says
        # itself what did not come.
        p = subprocess.run([sys.executable, a.hwbench, *command], env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=600)
        check(p.returncode == 0, "hwbench %s failed:\n%s" % (command[0], (p.stdout + p.stderr)[-3000:]))
        return p.stdout

    # What H5.08 expects: the clock in the foreground and no worker.
    if a.fault != "no-selection":
        mpremote(a, port_path(link, console), "exec", "import zeniba_settings as s\ns.save('clock', None)")
    run("init", "--note", "emulator")
    # The one use of the link: the mux opens it again after the reset, when the
    # terminal is another.
    port_path(link, console)
    run("mux", "start", "--device", link)
    try:
        out = run("run", "H5", "--only", "H5.08", "--emulated")
    finally:
        run("mux", "stop")
    check("PASS H5.08" in out, "hwbench did not pass H5.08:\n" + out)
    for line in out.splitlines():
        if line.startswith(("PASS", "    ok")):
            say("hwbench " + line.strip())


def booted(console):
    with open(console, "rb") as f:
        return BOOTED in f.read()


def emulate(a, work, say):
    state, console = os.path.join(work, "state"), os.path.join(work, "console.log")
    link = state + ".usb"  # where badgesim.py puts the port
    command = [sys.executable, os.path.join(HERE, "badgesim.py"), "--emulator", a.emulator, "--board", a.board,
               "--layout", a.layout, "--image", a.uf2, "--apps", a.apps, "--state", state]
    if a.sandbox:
        command += ["--bwrap", a.sandbox]
    start = time.monotonic()
    with open(console, "wb") as log:
        p = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                             start_new_session=True)
    try:
        while not (os.path.islink(link) and booted(console)):
            check(p.poll() is None, "badgesim ended with code %s" % p.returncode)
            check(time.monotonic() - start < 400, "the badge did not boot in 400 s")
            time.sleep(0.2)
        say("booted and port up after %.1f s" % (time.monotonic() - start))
        out = mpremote(a, port_path(link, console), "exec", "import sys; print(sys.implementation._machine)")
        check("Tufty 2350" in out, "mpremote exec printed %r" % out)
        say("mpremote exec: " + out.strip())
        copy(a, link, work, say)
        seconds = from_badge(port_path(link, console), a.size, console, a.fault)
        say("transfer from the badge: %d bytes in %.1f s, %.0f kB/s, after the badge stopped for the late reader"
            % (a.size, seconds, a.size / seconds / 1000))
        data = random.Random(13).randbytes(a.size)
        seconds = to_badge(port_path(link, console), data, a.fault)
        say("transfer to the badge: %d bytes in %.1f s, %.0f kB/s" % (a.size, seconds, a.size / seconds / 1000))
        interrupt(port_path(link, console), a.fault)
        say("Ctrl-C stops endless output")
        hwbench(a, link, work, say)
        out = mpremote(a, port_path(link, console), "exec", "print('back')")
        check("back" in out, "mpremote after the reset printed %r" % out)
        say("mpremote exec after the reset: ok")
        leave_then_stop(p, link, console, say)
    finally:
        # badgesim saves and ends. If it is killed, the emulator ends because
        # the port's socket closes.
        if p.poll() is None:
            p.kill()
        p.wait()
    check(not os.path.lexists(link), "the port is still there")


def leave_then_stop(p, link, console, say):
    """A program leaves while the badge waits for it, with input that the badge
    has not taken. The badge must go on. Then Ctrl-C at badgesim while the badge
    waits for the next one."""
    port = Port(port_path(link, console))
    try:
        stop_badge(port, LEFT, console)
        # LEFT reads nothing before its output is out, so all of this waits.
        # The limit of 1 s only ends the filling.
        sent = 0
        while sent < 1 << 20 and select.select([], [port.fd], [], 1)[1]:
            sent += os.write(port.fd, b"z" * 4096)
        check(sent < 1 << 20, "the badge took all input, so none of it waited")
    finally:
        port.close()
    # The console has all output, whether or not a program reads the port.
    end = time.monotonic() + 60
    while not said(console, b"usbcheck-printed"):
        check(time.monotonic() < end, "the badge is still stopped after the program closed the port")
        time.sleep(0.2)
    say("a program that left with input waiting did not stop the badge")
    port = Port(port_path(link, console))
    try:
        take_leftovers(port)
        stop_badge(port, ENDLESS, console)
        start = time.monotonic()
        p.send_signal(signal.SIGINT)
        code = p.wait(60)
        check(code == 0, "badgesim ended with code %d" % code)
        say("Ctrl-C ended the waiting badge in %.1f s" % (time.monotonic() - start))
    finally:
        port.close()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--emulator", required=True)
    p.add_argument("--board", required=True, help="tufty.yaml")
    p.add_argument("--uf2", required=True)
    p.add_argument("--apps", required=True)
    p.add_argument("--layout", required=True)
    p.add_argument("--mpremote", required=True)
    p.add_argument("--hwbench", default=os.path.join(HERE, "..", "hwbench", "hwbench.py"))
    p.add_argument("--size", type=int, default=1 << 18, help="bytes of each transfer, a multiple of 4096")
    p.add_argument("--cp-size", type=int, default=20000, help="bytes of the file that mpremote copies")
    p.add_argument("--cp-target", default="/usbcheck.bin", help="its path on the badge")
    p.add_argument("--sandbox", metavar="BWRAP", help="run the emulator in this bubblewrap")
    p.add_argument("--fault", choices=sorted(FAULTS), help="break one thing on purpose: the run must fail")
    p.add_argument("--report", help="folder for report.txt and the console log")
    a = p.parse_args(argv)
    check(a.size % 4096 == 0, "--size is not a multiple of 4096")

    start = time.monotonic()
    report = ["tufty2350-sim-usb"]
    if a.fault:
        report.append("planted fault: " + FAULTS[a.fault])

    def say(line):
        report.append(line)
        print(line, flush=True)

    # A short path: hwbench makes a Unix socket in it.
    work = os.path.realpath(tempfile.mkdtemp(prefix="usb-"))
    failed = True
    try:
        emulate(a, work, say)
        failed = False
    except Exception as e:  # every failure shows the console
        if not isinstance(e, Failure):
            traceback.print_exc()
        say("FAIL: %s: %s" % (type(e).__name__, e))
        console = os.path.join(work, "console.log")
        if os.path.isfile(console) and not os.path.islink(console):
            with open(console, "rb") as f:
                say("last console lines:\n" + smoke.tail(f.read()[-20000:].decode(errors="replace")))
    finally:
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

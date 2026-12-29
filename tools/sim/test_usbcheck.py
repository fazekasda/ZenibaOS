# SPDX-License-Identifier: Apache-2.0
"""Unit tests of the wait for a stopped badge in usbcheck.py, with a stand-in
for the badge on a pseudo-terminal."""

import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import tty
import unittest
from unittest import mock

import usbcheck

WARN = 0.2  # seconds that a write waits before the message, 3 in the emulator


class Badge(threading.Thread):
    """Prints without end and says once for each write that it waits, as the
    emulator does. Knows Ctrl-C, the raw REPL and the programs of stop_badge()."""

    def __init__(self, console):
        super().__init__(daemon=True)
        self.master, self.slave = os.openpty()
        tty.setraw(self.slave)
        os.set_blocking(self.master, False)
        self.path, self.console = os.ttyname(self.slave), console
        self.ended, self.typed = threading.Event(), b""
        self.late = False  # a message about an earlier write comes after the mark

    def log(self, data):
        with open(self.console, "ab") as f:
            f.write(data)

    def write(self, data):
        self.log(data)
        start, warned = time.monotonic(), False
        while data and not self.ended.is_set():
            try:
                data = data[os.write(self.master, data):]
            except BlockingIOError:
                if not warned and time.monotonic() - start > WARN:
                    self.log(b'level=WARN msg="' + usbcheck.STOPPED + b'"\n')
                    warned = True
                time.sleep(0.005)

    def input(self):
        try:
            self.typed += os.read(self.master, 65536)
        except BlockingIOError:
            time.sleep(0.005)

    def run(self):
        endless = True
        while not self.ended.is_set():
            self.input()
            if b"\x03" in self.typed:
                endless, self.typed = False, self.typed.rpartition(b"\x03")[2]
            if self.typed.startswith(b"\x01"):
                self.write(b"raw REPL; CTRL-B to exit\r\n>")
                self.typed = self.typed[1:]
            if b"\x04" in self.typed:
                code, _, self.typed = self.typed.partition(b"\x04")
                self.write(b"OKusbcheck-quiet %s\r\n" % re.search(rb"quiet (\d+)", code)[1])
                if self.late:
                    self.log(b'level=WARN msg="' + usbcheck.STOPPED + b'"\n')
                while b"g" not in self.typed and not self.ended.is_set():
                    self.input()
                self.typed = b""
                self.write(b"ready\r\n")
                endless = b"while True" in code
            if endless:
                self.write(b"x" * 60 + b"\r\n")

    def close(self):
        self.ended.set()
        self.join()
        os.close(self.master)
        os.close(self.slave)


class Stopped(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.console = os.path.join(folder.name, "console.log")
        open(self.console, "wb").close()
        self.badge = Badge(self.console)
        self.addCleanup(self.badge.close)
        self.badge.start()
        # The order that a slow computer can bring: the badge waits in a write,
        # and the emulator has said so, before the port is opened.
        end = time.monotonic() + 30
        while not usbcheck.said(self.console, usbcheck.STOPPED):
            self.assertLess(time.monotonic(), end)
            time.sleep(0.01)
        # Setting the mode drops what waits in the terminal, which would end the
        # write. Output that waits in the relay behind it would not be dropped.
        with mock.patch.object(usbcheck.tty, "setraw"):
            self.port = usbcheck.Port(self.badge.path)
        self.addCleanup(self.port.close)

    def stopped_in(self, number):
        """Whether the console says it about the program behind this mark."""
        with open(self.console, "rb") as f:
            return re.search(rb"(?s)usbcheck-quiet %d\r\nready\r\n.*badge is stopped" % number, f.read())

    # The real time that a step takes may add messages, but only before a mark.
    def test_a_write_that_waited_before_does_not_count(self):
        for number in range(2):
            usbcheck.stop_badge(self.port, usbcheck.ENDLESS, self.console, 60)
            self.assertTrue(self.stopped_in(number))
            self.assertEqual(self.port.until(b"ready\r\n", "ready", 60), b"ready\r\n")

    def test_a_program_that_prints_little_fails(self):
        self.badge.late = True
        with self.assertRaisesRegex(usbcheck.Failure, "no message that the badge is stopped"):
            usbcheck.stop_badge(self.port, "print('ready')\n", self.console, 1)


class Leftovers(unittest.TestCase):
    def test_input_that_comes_late_does_not_reach_the_prompt(self):
        # LEFT itself runs, in this Python. Between it and the port is a relay
        # that holds part of the input back for longer than any quiet period
        # that LEFT could take as the end.
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        tty.setraw(slave)
        stdin, relay = os.pipe()
        self.addCleanup(os.close, stdin)
        self.assertIn("range(6000)", usbcheck.LEFT)
        badge = subprocess.Popen([sys.executable, "-c", usbcheck.LEFT.replace("range(6000)", "range(1)")],
                                 stdin=stdin, stdout=master)
        self.addCleanup(badge.wait)
        self.addCleanup(badge.kill)

        def forward():
            data = b""
            while len(data) < 3000:
                data += os.read(master, 3000 - len(data))
            os.write(relay, data[:1000])
            time.sleep(2)
            os.write(relay, data[1000:])
            os.write(relay, os.read(master, 100))
            os.close(relay)

        thread = threading.Thread(target=forward, daemon=True)
        thread.start()
        port = usbcheck.Port(os.ttyname(slave))
        port.write(b"z" * 3000)
        port.close()
        port = usbcheck.Port(os.ttyname(slave))
        self.addCleanup(port.close)
        usbcheck.take_leftovers(port)
        self.assertEqual(badge.wait(30), 0)
        thread.join(30)
        # What the prompt would get.
        self.assertEqual(os.read(stdin, 65536), b"")


class Hwbench(unittest.TestCase):
    def test_the_step_runs_with_the_emulators_limits(self):
        commands = []

        def run(command, **options):
            commands.append(command[2:])
            return subprocess.CompletedProcess(command, 0, "PASS H5.08\n", "")

        with tempfile.TemporaryDirectory() as work, mock.patch.object(usbcheck, "mpremote"), \
                mock.patch.object(usbcheck, "port_path"), mock.patch.object(usbcheck.subprocess, "run", run):
            usbcheck.hwbench(mock.Mock(fault=None, hwbench="hwbench.py"), "link", work, lambda line: None)
        self.assertIn(["run", "H5", "--only", "H5.08", "--emulated"], commands)


if __name__ == "__main__":
    unittest.main()

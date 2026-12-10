# SPDX-License-Identifier: Apache-2.0
"""Tests for the fake badge REPL simulator."""

import os
import select
import tempfile
import termios
import time
import tty
import unittest

import fakebadge


def read_until(fd, expected, timeout=2.0):
    """Read from fd until `expected` shows up or the timeout passes."""
    buf = b""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        readable, _, _ = select.select([fd], [], [], 0.05)
        if not readable:
            continue
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        buf += chunk
        if expected in buf:
            break
    return buf


def wait_for(predicate, timeout=3.0):
    """Poll predicate until it is true or the timeout passes."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


class FakeBadgeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.link = os.path.join(tmp.name, "badge")

    def open_link(self):
        fd = os.open(self.link, os.O_RDWR | os.O_NOCTTY)
        # TCSANOW: the default TCSAFLUSH would discard output already queued
        # on the link (for example the boot text after a reset).
        tty.setraw(fd, termios.TCSANOW)
        state = {"fd": fd}

        def close():
            if state["fd"] is not None:
                os.close(state["fd"])
                state["fd"] = None

        self.addCleanup(close)
        return fd, close

    def start_badge(self):
        badge = fakebadge.FakeBadge(self.link).start()
        self.addCleanup(badge.stop)
        return badge

    def test_friendly_line(self):
        self.start_badge()
        fd, _ = self.open_link()
        os.write(fd, b"1+1\r")
        buf = read_until(fd, b"2\r\n>>> ")
        self.assertIn(b"2\r\n>>> ", buf)

    def test_friendly_print(self):
        self.start_badge()
        fd, _ = self.open_link()
        os.write(fd, b"print('hi')\r")
        buf = read_until(fd, b"hi\r\n>>> ")
        self.assertIn(b"hi\r\n>>> ", buf)

    def test_ctrl_c(self):
        badge = self.start_badge()
        fd, _ = self.open_link()
        os.write(fd, b"\x03")
        buf = read_until(fd, b"\r\nKeyboardInterrupt: \r\n>>> ")
        self.assertIn(b"\r\nKeyboardInterrupt: \r\n>>> ", buf)

        badge.app_running = True
        os.write(fd, b"\x03")
        expected = (
            b'Traceback (most recent call last):\r\n'
            b'  File "main.py", line 1\r\n'
            b"KeyboardInterrupt: \r\n"
            b">>> "
        )
        buf = read_until(fd, expected)
        self.assertIn(expected, buf)

    def test_raw_repl_round_trip(self):
        self.start_badge()
        fd, _ = self.open_link()
        os.write(fd, b"\r\x03\x03")
        os.write(fd, b"\x01")
        buf = read_until(fd, b"raw REPL; CTRL-B to exit\r\n>")
        self.assertIn(b"raw REPL; CTRL-B to exit\r\n>", buf)

        os.write(fd, b"print(6*7)\x04")
        buf = read_until(fd, b"OK42\r\n\x04\x04>")
        self.assertIn(b"OK42\r\n\x04\x04>", buf)

    def test_raw_repl_exception(self):
        self.start_badge()
        fd, _ = self.open_link()
        os.write(fd, b"\r\x03\x03")
        os.write(fd, b"\x01")
        read_until(fd, b"raw REPL; CTRL-B to exit\r\n>")
        os.write(fd, b"1/0\x04")
        buf = read_until(fd, b"\x04>")
        self.assertIn(b"OK\x04Traceback", buf)
        self.assertIn(b"ZeroDivisionError", buf)
        self.assertIn(b"\x04>", buf)

    def test_ctrl_b_leaves_raw_mode(self):
        self.start_badge()
        fd, _ = self.open_link()
        os.write(fd, b"\r\x03\x03\x01")
        read_until(fd, b"raw REPL; CTRL-B to exit\r\n>")
        os.write(fd, b"\x02")
        buf = read_until(fd, b">>> ")
        self.assertIn(b">>> ", buf)

    def test_emit_is_readable(self):
        badge = self.start_badge()
        fd, _ = self.open_link()
        badge.emit("hello\r\n")
        buf = read_until(fd, b"hello\r\n")
        self.assertIn(b"hello\r\n", buf)

    def test_disconnect_and_connect(self):
        badge = self.start_badge()
        fd, close = self.open_link()
        os.write(fd, b"1+1\r")
        read_until(fd, b"2\r\n>>> ")
        close()

        badge.disconnect()
        self.assertFalse(os.path.lexists(self.link))

        badge.connect()
        self.assertTrue(os.path.lexists(self.link))
        fd, _ = self.open_link()
        os.write(fd, b"2*21\r")
        buf = read_until(fd, b"42\r\n>>> ")
        self.assertIn(b"42\r\n>>> ", buf)

        self.assertIn(b"1+1\r", badge.received())

    def test_machine_reset_boots_again(self):
        self.start_badge()
        fd, close = self.open_link()
        os.write(fd, b"machine.reset()\r")
        self.assertTrue(wait_for(lambda: not os.path.lexists(self.link)))
        close()
        self.assertTrue(wait_for(lambda: os.path.lexists(self.link)))

        fd, _ = self.open_link()
        buf = read_until(fd, b"ZenibaOS: boot\r\n>>> ")
        self.assertIn(b"ZenibaOS: boot\r\n>>> ", buf)


if __name__ == "__main__":
    unittest.main()
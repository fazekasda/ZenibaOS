# SPDX-License-Identifier: Apache-2.0
"""Unit tests of usbserial.py, with the emulator's end of the socket played by
the test."""

import fcntl
import hashlib
import os
import select
import shutil
import tempfile
import termios
import threading
import time
import unittest
from unittest import mock

import usbserial

# Every byte value, and enough to fill every buffer on the way many times.
DATA = bytes(range(256)) * 4096


def wait_for(what, done, seconds=10):
    deadline = time.monotonic() + seconds
    while not done():
        if time.monotonic() > deadline:
            raise AssertionError("no %s" % what)
        time.sleep(0.005)


class UsbSerialTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        self.link = os.path.join(folder, "usb")
        self.lines = []
        self.usb = usbserial.UsbSerial(self.link, report=self.lines.append)
        self.emu = self.usb._child.dup()
        self.usb.started()
        self.addCleanup(self.usb.close)
        self.addCleanup(self.emu.close)
        self.emu.settimeout(10)

    def plug(self, n=1):
        self.emu.send(b"A" + bytes([n]))
        self.assertEqual(self.emu.recv(100), b"A" + bytes([n]))
        self.assertTrue(usbserial.check_port(self.link).startswith("/dev/pts/"))

    def open_port(self):
        fd = os.open(self.link, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        self.addCleanup(self.close_port, fd)
        return fd

    def close_port(self, fd):
        try:
            os.close(fd)
        except OSError:
            pass

    def read_port(self, fd, size):
        got = b""
        while len(got) < size:
            self.assertTrue(select.select([fd], [], [], 10)[0], "port silent after %d bytes" % len(got))
            got += os.read(fd, size - len(got))
        return got

    def send_output(self, data):
        for i in range(0, len(data), 64):
            self.emu.send(b"D" + data[i:i + 64])

    def test_no_port_before_the_console_is_up(self):
        self.assertFalse(os.path.lexists(self.link))

    def test_output_without_a_program_is_discarded_and_nothing_blocks(self):
        self.plug()
        sender = threading.Thread(target=self.send_output, args=(DATA,), daemon=True)
        sender.start()
        sender.join(20)
        self.assertFalse(sender.is_alive(), "output blocked although nobody has the port open")
        time.sleep(0.1)
        fd = self.open_port()
        self.emu.send(b"Dlater")
        self.assertEqual(self.read_port(fd, 5), b"later")

    def test_first_output_waits_for_a_program(self):
        self.plug()
        self.emu.send(b"Dboot line")
        time.sleep(0.2)
        fd = self.open_port()
        self.assertEqual(self.read_port(fd, 9), b"boot line")

    def test_slow_reader_blocks_the_emulator_and_loses_nothing(self):
        self.plug()
        fd = self.open_port()
        sender = threading.Thread(target=self.send_output, args=(DATA,), daemon=True)
        sender.start()
        time.sleep(0.5)
        self.assertTrue(sender.is_alive(), "1 MiB was taken although nothing was read")
        got = self.read_port(fd, len(DATA))
        sender.join(10)
        self.assertEqual(hashlib.sha256(got).digest(), hashlib.sha256(DATA).digest())

    def test_input_arrives_whole(self):
        self.plug()
        fd = self.open_port()
        os.set_blocking(fd, True)

        def write():
            rest = memoryview(DATA)
            while rest:
                rest = rest[os.write(fd, rest):]

        writer = threading.Thread(target=write, daemon=True)
        writer.start()
        time.sleep(0.3)
        self.assertTrue(writer.is_alive(), "1 MiB was taken although the emulator read nothing")
        got = bytearray()
        while len(got) < len(DATA):
            message = self.emu.recv(8192)
            self.assertEqual(message[:1], b"D")
            got += message[1:]
        writer.join(10)
        self.assertEqual(bytes(got), DATA)

    def test_input_written_just_before_close_arrives(self):
        self.plug()
        fd = self.open_port()
        os.write(fd, b"last words")
        os.close(fd)
        self.assertEqual(self.emu.recv(100), b"Dlast words")

    def test_input_still_flows_while_output_is_blocked(self):
        self.plug()
        fd = self.open_port()
        sender = threading.Thread(target=self.send_output, args=(DATA,), daemon=True)
        sender.start()
        time.sleep(0.3)
        os.write(fd, b"\x03")
        self.assertEqual(self.emu.recv(100), b"D\x03")
        self.read_port(fd, len(DATA))
        sender.join(10)

    def test_next_program_does_not_get_old_output(self):
        self.plug()
        fd = self.open_port()
        self.emu.send(b"Dunread")
        self.assertTrue(select.select([fd], [], [], 10)[0])
        os.close(fd)
        time.sleep(0.2)
        fd = self.open_port()
        time.sleep(0.1)
        self.emu.send(b"Dfresh")
        self.assertEqual(self.read_port(fd, 5), b"fresh")

    def read_all_input(self, size):
        got = bytearray()
        while len(got) < size:
            message = self.emu.recv(8192)
            self.assertEqual(message[:1], b"D")
            got += message[1:]
        return bytes(got)

    def fill_input(self, fd):
        """Writes until the port takes no more. The emulator reads nothing."""
        sent, quiet = bytearray(), time.monotonic()
        while time.monotonic() - quiet < 0.3:
            try:
                chunk = DATA[len(sent):len(sent) + 4096]
                sent += chunk[:os.write(fd, chunk)]
                quiet = time.monotonic()
            except BlockingIOError:
                time.sleep(0.01)
            self.assertLess(len(sent), len(DATA), "the port took 1 MiB although the emulator read nothing")
        return bytes(sent)

    def test_output_is_dropped_when_the_program_left_while_its_input_waits(self):
        self.plug()
        fd = self.open_port()
        sender = threading.Thread(target=self.send_output, args=(DATA,), daemon=True)
        sender.start()
        time.sleep(0.3)
        sent = self.fill_input(fd)
        os.close(fd)
        sender.join(10)
        self.assertFalse(sender.is_alive(), "the emulator still waits for a program that left")
        time.sleep(0.5)  # the rest of the output is on its way, and is dropped too
        fd = self.open_port()
        time.sleep(0.1)
        self.emu.send(b"Dfresh")
        self.assertEqual(self.read_port(fd, 5), b"fresh")
        self.assertEqual(self.read_all_input(len(sent)), sent)

    def test_the_next_program_gets_a_raw_port(self):
        self.plug()
        fd = self.open_port()
        mode = termios.tcgetattr(fd)
        mode[1] |= termios.OPOST | termios.ONLCR
        mode[3] |= termios.ICANON | termios.ECHO
        termios.tcsetattr(fd, termios.TCSANOW, mode)
        time.sleep(0.1)
        os.close(fd)
        time.sleep(0.2)
        fd = self.open_port()
        self.emu.send(b"D\n\x03")
        self.assertEqual(self.read_port(fd, 2), b"\n\x03")

    def new_port_works(self, data):
        def opens():
            try:
                os.close(os.open(self.link, os.O_RDWR | os.O_NOCTTY))
                return True
            except OSError:
                return False

        # The new terminal can have the old one's number.
        wait_for("new port", opens)
        time.sleep(0.1)
        self.assertIn("making a new one", "\n".join(self.lines))
        fd = self.open_port()
        self.emu.send(b"D" + data)
        self.assertEqual(self.read_port(fd, len(data)), data)
        self.assertTrue(self.usb._thread.is_alive())

    def exclusive(self):
        fd = self.open_port()
        fcntl.ioctl(fd, termios.TIOCEXCL)
        return fd

    def test_exclusive_program_closes_the_port(self):
        self.plug()
        fd = self.exclusive()
        time.sleep(0.1)
        os.close(fd)
        if os.geteuid():  # root can open it anyway, and keeps the port
            self.new_port_works(b"again")

    def test_exclusive_program_closes_the_port_at_once(self):
        self.plug()
        time.sleep(0.6)
        fd = self.exclusive()
        os.close(fd)
        if os.geteuid():
            self.new_port_works(b"again")

    def test_reset_while_an_exclusive_program_has_the_port(self):
        self.plug(1)
        fd = self.exclusive()
        self.emu.send(b"Dbye")
        self.emu.send(b"X")
        self.assertEqual(self.read_port(fd, 3), b"bye")
        wait_for("unplug", lambda: not os.path.lexists(self.link))
        self.plug(2)
        again = self.open_port()
        self.emu.send(b"Dhello")
        self.assertEqual(self.read_port(again, 5), b"hello")

    def test_a_port_that_cannot_be_made_does_not_end_the_badge(self):
        with mock.patch.object(os, "symlink", side_effect=PermissionError("no")):
            self.emu.send(b"A\x01")
            self.assertEqual(self.emu.recv(100), b"A\x01")
            self.send_output(DATA[:1 << 16])
        self.assertFalse(os.path.lexists(self.link))
        self.assertIn("no port until the badge resets", "\n".join(self.lines))
        self.emu.send(b"X")
        self.plug(2)

    def test_reset_hangs_up_and_comes_back(self):
        self.plug(1)
        fd = self.open_port()
        self.emu.send(b"Dbye")
        self.emu.send(b"X")
        self.assertEqual(self.read_port(fd, 3), b"bye")
        wait_for("unplug", lambda: not os.path.lexists(self.link))

        def hung_up():
            try:
                return select.select([fd], [], [], 0)[0] and not os.read(fd, 100)
            except OSError:
                return True

        wait_for("hangup", hung_up)
        self.plug(2)
        again = self.open_port()
        self.emu.send(b"Dhello")
        self.assertEqual(self.read_port(again, 5), b"hello")

    def test_port_is_raw(self):
        self.plug()
        fd = self.open_port()
        self.emu.send(b"D\r\n\x03\x04")
        self.assertEqual(self.read_port(fd, 4), b"\r\n\x03\x04")
        time.sleep(0.1)
        self.emu.settimeout(0.2)
        with self.assertRaises(OSError):  # no echo of the output as input
            self.emu.recv(100)

    def test_emulator_end_removes_the_port(self):
        self.plug()
        self.emu.close()
        self.usb._child.close()
        wait_for("removed port", lambda: not os.path.lexists(self.link))
        wait_for("end of the relay", lambda: not self.usb._thread.is_alive())

    def test_close_ends_a_relay_that_has_output_waiting(self):
        self.plug()
        self.open_port()
        threading.Thread(target=lambda: self.ignore_errors(self.send_output, DATA), daemon=True).start()
        time.sleep(0.3)
        usbserial._END_S, saved = 0.5, usbserial._END_S
        try:
            self.usb.close()
        finally:
            usbserial._END_S = saved
        self.assertFalse(os.path.lexists(self.link))

    def ignore_errors(self, work, *args):
        try:
            work(*args)
        except OSError:
            pass


class PathTest(unittest.TestCase):
    def test_only_the_link_of_an_earlier_run_is_replaced(self):
        with tempfile.TemporaryDirectory() as folder:
            mine, link = os.path.join(folder, "file"), os.path.join(folder, "link")
            open(mine, "w").close()
            os.symlink(mine, link)
            for path in (mine, link):
                with self.assertRaises(FileExistsError):
                    usbserial.UsbSerial(path)
            self.assertEqual(os.readlink(link), mine)
            os.unlink(link)
            os.symlink("/dev/pts/999", link)
            with usbserial.UsbSerial(link, report=print):
                self.assertFalse(os.path.lexists(link))

    def test_check_port_refuses_other_devices(self):
        for path in ("/dev/null", "/dev/ttyACM0", __file__):
            with self.assertRaises(ValueError):
                usbserial.check_port(path)


if __name__ == "__main__":
    unittest.main()

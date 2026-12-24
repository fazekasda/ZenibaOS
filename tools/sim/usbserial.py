#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The emulated badge's USB serial port as a pseudo-terminal (emulator task
E07). See README.md, "USB serial".

The emulator runs in a sandbox with its own /dev, so the host makes the
pseudo-terminal. A SOCK_SEQPACKET socket pair joins the two, one message per
event (the emulator's side is internal/devices/usbserial.go in patch 0010):

    from the emulator   'A' n     the console is up, connection number n
                        'X'       the badge went away (reset or detach)
                        'D' data  console output
    to the emulator     'A' n     there is a port for connection n
                        'D' data  console input

The port is a symlink that exists while the badge's console does, so tools see
an unplug and a new plug as with a badge.

Nothing is dropped on the way to a program that has the port open: the socket is
not read while the pseudo-terminal is full, which stops the emulator, and the
pseudo-terminal is not read while the socket is full. Output that nobody has the
port open for is discarded here; the emulator still prints it. A new port's
first output waits half a second for a program to open it, so that a watcher
which opens the port again after a reset gets the boot lines.

The relay is a thread. To use it:

    with UsbSerial(state + ".usb") as usb:
        p = subprocess.Popen(command + usb.args, pass_fds=usb.pass_fds)
        usb.started()
        p.wait()
"""

import fcntl
import os
import select
import socket
import struct
import sys
import termios
import threading
import time
import traceback
import tty

_HOST_POLL_MS = 20  # how often to look for a program that opened the port
_DRAIN_S = 1.0  # how long an unplugged port waits for its program to read
_HOLD_S = 0.5  # how long a new port keeps its output for a first program
_END_S = 2.0  # how long close() waits for the last output
_PROBE_S = 0.5  # how often to look whether a port without a program still opens
_READ = 4096  # the emulator's largest message is this and the type byte


def check_port(path):
    """Refuses a path that is not a pseudo-terminal, so that a test can never
    reach a real badge. Returns the terminal itself: open that, so that nothing
    can change between this check and the use."""
    real = os.path.realpath(path)
    if not real.startswith("/dev/pts/"):
        raise ValueError("%s is %s, not a pseudo-terminal of the emulator" % (path, real))
    return real


class UsbSerial:
    def __init__(self, link, report=None):
        """link is where the port appears. Only a link to a pseudo-terminal, as a
        killed run leaves it, is replaced. report takes the relay's messages, one
        line each, from its thread, and must not block."""
        self._report = report or (lambda line: print(line, file=sys.stderr, flush=True))
        self._probe = 0.0  # when to try the port next
        self.link = os.path.abspath(link)
        if os.path.lexists(self.link):
            if not (os.path.islink(self.link) and os.readlink(self.link).startswith("/dev/pts/")):
                raise FileExistsError("%s is taken and is not the link of an earlier run; "
                                      "pick another --state name" % self.link)
            os.unlink(self.link)  # left over from a run that was killed
        self._sock, self._child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self._sock.setblocking(False)
        self.args = ["-usb-serial-fd", str(self._child.fileno())]
        self.pass_fds = (self._child.fileno(),)
        self._wake_r, self._wake_w = os.pipe()
        self._master = None
        self._name = None  # the slave's path
        self._open = False  # a program has the port open
        self._to_port = b""
        self._to_emulator = []
        self._hold = 0.0  # until then, output waits for a first program
        self._thread = threading.Thread(target=self._run, name="usbserial", daemon=True)

    def started(self):
        """Call once the emulator has its end of the socket."""
        self._child.close()
        self._thread.start()

    def close(self):
        """Ends the relay, after the last output of an emulator that has
        exited. An emulator that still runs sees the socket close and stops."""
        if self._thread.is_alive():
            # The emulator's end closes with it, and the thread ends by itself.
            self._thread.join(_END_S)
        if self._thread.is_alive():
            os.write(self._wake_w, b"x")
            self._thread.join()
        self._child.close()
        self._sock.close()
        self._drop()
        for fd in (self._wake_r, self._wake_w):
            if fd >= 0:
                os.close(fd)
        self._wake_r = self._wake_w = -1

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---- the port ----

    def _plug(self):
        """Puts a new port in the place of the old one, if there is one."""
        self._unplug()
        master, slave = os.openpty()
        try:
            tty.setraw(slave)
            self._name = os.ttyname(slave)
        finally:
            os.close(slave)  # so that the master tells whether a program has it open
        os.set_blocking(master, False)
        self._master = master
        self._open = False
        self._hold = time.monotonic() + _HOLD_S
        temporary = "%s.%d" % (self.link, os.getpid())
        os.symlink(self._name, temporary)
        os.replace(temporary, self.link)
        self._report("usbserial: the port is %s" % self._name)

    def _unlink(self):
        try:
            if os.path.islink(self.link) and os.readlink(self.link) == self._name:
                os.unlink(self.link)
        except FileNotFoundError:
            pass

    def _slave(self, work):
        fd = os.open(self._name, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            return work(fd)
        finally:
            os.close(fd)

    def _unplug(self, drain=True):
        """Removes the port. Its program gets a hangup."""
        if self._master is None:
            return
        try:
            self._unlink()
            if drain and self._port_open():
                self._drain()
        finally:
            os.close(self._master)
            self._master = None
            self._open = False
            self._to_port = b""

    def _drain(self):
        """Waits for the program to read: closing the master discards the rest."""
        def unread(fd):
            return struct.unpack("i", fcntl.ioctl(fd, termios.FIONREAD, b"\0" * 4))[0]

        deadline = time.monotonic() + _DRAIN_S
        quiet = 0
        while quiet < 3 and time.monotonic() < deadline and self._port_open():
            time.sleep(0.01)
            try:
                quiet = quiet + 1 if not self._slave(unread) else 0
            except OSError:
                quiet = 0  # the program keeps the port to itself (TIOCEXCL): wait the whole time

    def _drop(self):
        """Removes the port at once, whatever fails on the way."""
        try:
            self._unplug(drain=False)
        except OSError as e:
            self._report("usbserial: %s" % e)

    def _guard(self, work):
        """An error at the port costs that port, not the badge: a new one takes
        its place."""
        try:
            work()
            return
        except OSError as e:
            self._report("usbserial: the port failed (%s), making a new one" % e)
        try:
            # Input that is in the old port already is not lost with it.
            while self._master is not None:
                try:
                    data = os.read(self._master, _READ)
                except OSError:
                    break
                if not data:
                    break
                self._to_emulator.append(b"D" + data)
            self._plug()
        except OSError as e:
            self._report("usbserial: no port until the badge resets: %s" % e)
            self._drop()

    def _port_events(self):
        p = select.poll()
        p.register(self._master, select.POLLIN)
        return dict(p.poll(0)).get(self._master, 0)

    def _port_open(self):
        """Whether a program has the port open. The master reports a hangup
        while none has."""
        return self._master is not None and not self._port_events() & select.POLLHUP

    def _closed(self):
        """The program closed the port: what it did not read is not for the
        next one, and it may have left the port in another mode. Its input that
        still waits is not touched."""
        self._open = False
        self._to_port = b""

        def reset(fd):
            termios.tcflush(fd, termios.TCIFLUSH)
            tty.setraw(fd, termios.TCSANOW)

        self._slave(reset)

    def _try_port(self):
        """A program that set TIOCEXCL and closed the port between two looks
        would leave it closed for everyone."""
        try:
            self._slave(lambda fd: None)
        except OSError:
            if not self._port_open():
                raise

    # ---- the relay ----

    def _run(self):
        try:
            self._relay()
        except Exception:
            traceback.print_exc()
            self._report("usbserial: the port %s is gone" % self.link)
        finally:
            self._drop()
            self._sock.close()  # the emulator sees this and stops

    def _relay(self):
        while True:
            events = 0
            if self._master is not None:
                events = self._port_events()
                if not events & select.POLLHUP:
                    self._open = True
                elif self._open:
                    # At once, also while its input waits: the badge may be
                    # stopped in the write of this output, and takes no input.
                    self._guard(self._closed)
                elif time.monotonic() >= self._probe:
                    self._probe = time.monotonic() + _PROBE_S
                    self._guard(self._try_port)
            holding = self._master is not None and not self._open and time.monotonic() < self._hold
            waiting = bool(self._to_port) or holding  # output is not read
            poll = select.poll()
            poll.register(self._wake_r, select.POLLIN)
            wanted = (0 if waiting else select.POLLIN) | (select.POLLOUT if self._to_emulator else 0)
            if wanted:
                poll.register(self._sock, wanted)
            if self._master is not None:
                # Bytes written just before the program closed the port are
                # still read. A hangup alone would end the poll at once.
                wanted = 0 if self._to_emulator or not events & select.POLLIN and events & select.POLLHUP else select.POLLIN
                if self._to_port and not events & select.POLLHUP:
                    wanted |= select.POLLOUT
                if wanted:
                    poll.register(self._master, wanted)
            ready = dict(poll.poll(None if self._master is None else _HOST_POLL_MS))
            if self._wake_r in ready:
                return
            if self._master is not None:
                events = ready.get(self._master, 0)
                self._guard(lambda: self._port_io(events))
            sock = ready.get(self._sock.fileno(), 0)
            if sock & select.POLLOUT:
                self._send()
            if sock & (select.POLLIN | select.POLLHUP | select.POLLERR) and not waiting and not self._to_port:
                if not self._receive():
                    try:
                        self._unplug()
                    except OSError as e:
                        self._report("usbserial: %s" % e)
                    return
            elif sock & (select.POLLHUP | select.POLLERR):
                time.sleep(_HOST_POLL_MS / 1000)  # the emulator left, output waits

    def _port_io(self, events):
        if events & select.POLLIN and not self._to_emulator:
            try:
                data = os.read(self._master, _READ)
            except (BlockingIOError, OSError):
                data = b""  # EIO: the program closed the port
            if data:
                self._to_emulator.append(b"D" + data)
                self._send()
        if events & select.POLLOUT and self._to_port:
            try:
                self._to_port = self._to_port[os.write(self._master, self._to_port):]
            except BlockingIOError:
                pass

    def _send(self):
        while self._to_emulator:
            try:
                self._sock.send(self._to_emulator[0])
            except BlockingIOError:
                return
            except OSError:
                self._to_emulator = []  # the emulator left
                return
            del self._to_emulator[0]

    def _receive(self):
        """One message of the emulator. False at its end."""
        try:
            # recv, not recvmsg: descriptors the emulator sends are not taken.
            message = self._sock.recv(_READ + 1)
        except BlockingIOError:
            return True
        except ConnectionResetError:
            return False
        if not message:
            return False
        kind, payload = message[:1], message[1:]
        if kind == b"A" and len(payload) == 1:
            self._to_emulator = []  # input for the port of an earlier boot
            self._guard(self._plug)
            self._to_emulator = [message] + self._to_emulator
            self._send()
        elif kind == b"X":
            self._to_emulator = []
            try:
                self._unplug()
            except OSError as e:
                self._report("usbserial: %s" % e)
        elif kind == b"D" and self._port_open():
            self._open = True
            self._to_port = payload
            self._guard(lambda: self._port_io(select.POLLOUT))
        return True

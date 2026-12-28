#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The emulated badge's USB port as a USB/IP server (emulator task E11). See
README.md, "USB over IP".

The emulator hands the badge's USB controller to this program over a stream
socket (-usb-host-fd, patch 0015; the message format is in the comment at the
top of internal/devices/usbhost.go). This program is the badge's host until a
Linux client imports the device with `usbip attach`:

  - When the badge attaches, it is enumerated here first: descriptors,
    SET_ADDRESS and strings. The first control transfer takes seconds in the
    emulator, more than the 5 s that Linux allows on a slow computer. Only then
    is the device offered. The kernel (vhci_hcd) never sends SET_ADDRESS.
  - When the badge restarts or detaches, the client's connection is closed,
    which is an unplug for Linux. The client has to attach again. Before the
    close, the server takes what the client still sends, until the client has
    been quiet for a moment. vhci_hcd of Linux 6.18 can lose a transfer that
    it has not sent yet when the connection ends, and then a close of the
    serial port and the USB hub worker wait for it forever. Meanwhile a
    control transfer fails, and a bulk or interrupt transfer gets no answer:
    an error would make usb-storage reset the device. Linux ends those when
    the connection closes.
  - When the client leaves, the badge gets a bus reset and is enumerated again.
    A client that comes back can cancel a transfer of its earlier connection.
    That cancel is answered too, after a moment (_answer_old).

The server listens on 127.0.0.1 only. It serves one device to one client at a
time. It follows Documentation/usb/usbip_protocol.rst of Linux 6.18 and
drivers/usb/usbip. Nothing is dropped: it stops reading the badge while the
client does not read, which stops the emulator. It also stops reading a client
that does not take its replies.

To use it:

    with UsbIp(port) as usb:
        p = subprocess.Popen(command + usb.args, pass_fds=usb.pass_fds)
        usb.started()
        p.wait()
"""

import errno
import os
import selectors
import socket
import struct
import sys
import threading
import time
import traceback

ADDRESS = "127.0.0.1"  # never anything else: any client can use the badge
BUSID = "1-1"
_BUSNUM, _DEVNUM = 1, 2
DEVID = _BUSNUM << 16 | _DEVNUM
_SPEED_FULL = 2  # enum usb_device_speed
_DEVICE_PATH = "/zenibaos/sim/1-1"

VERSION = 0x0111
_REQ_DEVLIST, _REP_DEVLIST, _REQ_IMPORT, _REP_IMPORT = 0x8005, 0x0005, 0x8003, 0x0003
_ST_OK, _ST_BUSY, _ST_NODEV = 0, 2, 4  # tools/usb/usbip/libsrc/usbip_common.h
_CMD_SUBMIT, _CMD_UNLINK, _RET_SUBMIT, _RET_UNLINK = 1, 2, 3, 4
_HEADER = struct.Struct(">IIIIIIIIII8s")  # of CMD_SUBMIT, 48 bytes
_RET = struct.Struct(">IIIIIiIIII8x")  # of RET_SUBMIT, 48 bytes
_RET_UN = struct.Struct(">IIIIIi24x")
# include/uapi/linux/usbip.h
_SHORT_NOT_OK, _ZERO_PACKET = 0x0001, 0x0040
_NOT_ISO = (0, 0xFFFFFFFF)

# What the emulator reports for a transfer.
_OK, _STALL, _UNLINKED, _GONE, _ERROR = range(5)

MAX_LENGTH = 1 << 20  # of one transfer, the emulator's limit; Linux asks for about 120 KiB
# Open transfers of a client, below the emulator's 256 and 16 MiB.
MAX_OPEN = 128
MAX_BYTES = 8 << 20
_MAX_ISO = 1024
_HIGH = 4 << 20  # of bytes waiting for a socket: stop reading the other side
_CHUNK = 1 << 16
_PENDING_CLIENTS = 8  # connections that have not imported yet
_REQUEST_S = 10  # to send a request
_CLOSING_S = 5  # to take the last bytes
_QUIET_S = 1.0  # without a transfer, before the client of a gone badge is closed
_OLD_S = 1.0  # for the transfer of a cancel that came before any transfer
_RETRIES = 2  # of a failed enumeration, each after a bus reset


class ProtocolError(Exception):
    pass


class _Gone(Exception):
    """The badge left during the enumeration."""


class _Stream:
    """A non-blocking socket with its two buffers."""

    def __init__(self, sock):
        sock.setblocking(False)
        self.sock = sock
        self.inbuf = bytearray()
        self.out = bytearray()
        self.events = 0

    def fill(self):
        """Reads once. False at the end of the stream."""
        try:
            data = self.sock.recv(_CHUNK)
        except BlockingIOError:
            return True
        except OSError:
            return False
        self.inbuf += data
        return bool(data)

    def flush(self):
        """Writes what the socket takes. False if it is broken."""
        while self.out:
            try:
                n = self.sock.send(memoryview(self.out)[:_CHUNK])
            except BlockingIOError:
                break
            except OSError:
                return False
            del self.out[:n]
        return True


class _Urb:
    def __init__(self, seq, ep, direction_in, length, flags, start):
        self.seq, self.ep, self.direction_in, self.length, self.flags = seq, ep, direction_in, length, flags
        self.start = start
        self.control = ep == 0
        self.unlink = None  # the seqnum of the CMD_UNLINK


class _Client(_Stream):
    def __init__(self, sock):
        super().__init__(sock)
        self.deadline = time.monotonic() + _REQUEST_S
        self.imported = False
        self.closing = False
        self.gone_until = None  # the badge is gone: close at this time at the latest
        self.late = set()  # seqnums of a gone badge's transfers that get no answer
        self.urbs = {}  # emulator transfer id -> _Urb
        self.seqs = {}  # seqnum -> emulator transfer id
        self.last = None  # seqnum submitted; Linux submits in rising order, modulo 2**32
        self.early = {}  # seqnum not submitted yet -> seqnum of its CMD_UNLINK
        self.old = {}  # those of them that can be of an earlier connection -> until when to wait for the transfer
        self.answered = set()  # those of them that were answered without the transfer
        self.bytes = 0
        self.longest = 0.0  # control transfer, seconds


class Device:
    """What the enumeration found."""

    def __init__(self, descriptor, config):
        if len(descriptor) != 18 or len(config) < 9:
            raise ProtocolError("short descriptors")
        self.vendor, self.product, self.bcd = struct.unpack_from("<HHH", descriptor, 8)
        self.device_class = descriptor[4:7]
        self.ep0_size = descriptor[7]
        self.string_indices = descriptor[14:17]
        self.configurations = descriptor[17]
        self.configuration = config[5]
        self.interfaces = []  # (class, subclass, protocol) of alternate setting 0
        self.endpoints = {}  # address -> packet size
        at = 0
        while at < len(config):
            size = config[at]
            kind = config[at + 1] if at + 1 < len(config) else 0
            if size < 2 or at + size > len(config):
                raise ProtocolError("bad configuration descriptor")
            if kind == 4 and size >= 9 and config[at + 3] == 0:
                self.interfaces.append(config[at + 5:at + 8])
            elif kind == 5 and size >= 7:
                self.endpoints[config[at + 2]] = struct.unpack_from("<H", config, at + 4)[0] & 0x7FF
            at += size
        self.manufacturer = self.name = self.serial = ""

    def record(self):
        """struct usbip_usb_device."""
        return (_DEVICE_PATH.encode().ljust(256, b"\0") + BUSID.encode().ljust(32, b"\0")
                + struct.pack(">IIIHHH", _BUSNUM, _DEVNUM, _SPEED_FULL, self.vendor, self.product, self.bcd)
                + self.device_class + bytes((self.configuration, self.configurations, len(self.interfaces))))


def _op(code, status):
    return struct.pack(">HHI", VERSION, code, status)


class UsbIp:
    def __init__(self, port=3240, report=None):
        """Listens on 127.0.0.1:port; 0 takes a free port. report takes the
        messages, one line each, from the server's thread, and must not block."""
        self._report = report or (lambda line: print(line, file=sys.stderr, flush=True))
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._listener.bind((ADDRESS, port))
            self._listener.listen()
        except BaseException:
            self._listener.close()
            raise
        self._listener.setblocking(False)
        self.address, self.port = self._listener.getsockname()
        mine, self._child = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        self._emulator = _Stream(mine)
        self.args = ["-usb-host-fd", str(self._child.fileno())]
        self.pass_fds = (self._child.fileno(),)
        self._wake_r, self._wake_w = os.pipe()
        self._clients = []
        self._active = None  # the client that imported the device
        self._selector = selectors.DefaultSelector()
        self._device = None  # offered to clients when not None
        self._conn = None  # the emulator's number of the device that is there
        self._next_id = 0  # transfer ids are never used twice
        self._enumeration = None
        self._enum_id = None
        self._enum_start = 0.0
        self._retries = 0
        self.longest_enumeration = 0.0
        self.failed = False  # the server's thread ended on an error
        self._thread = threading.Thread(target=self._run, name="usbip", daemon=True)

    def started(self):
        """Call once the emulator has its end of the socket."""
        self._child.close()
        self._report("usbip: listening on %s:%d, bus id %s" % (self.address, self.port, BUSID))
        self._thread.start()

    def close(self):
        """Ends the server, after the emulator has exited. An emulator that
        still runs sees the socket close and stops."""
        if self._thread.is_alive():
            self._thread.join(2)
        if self._thread.is_alive():
            os.write(self._wake_w, b"x")
            self._thread.join()
        self._child.close()
        self._shut()
        for fd in (self._wake_r, self._wake_w):
            if fd >= 0:
                os.close(fd)
        self._wake_r = self._wake_w = -1

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _shut(self):
        for c in list(self._clients):
            self._remove(c)
        self._listener.close()
        self._emulator.sock.close()

    # ---- the loop ----

    def _run(self):
        try:
            self._loop()
        except Exception:
            self.failed = True
            traceback.print_exc()
            self._report("usbip: the server is gone")
        finally:
            self._shut()  # the emulator sees this and stops
            self._selector.close()

    def _watch(self, stream, events):
        if events == stream.events:
            return
        if not stream.events:
            self._selector.register(stream.sock, events, stream)
        elif not events:
            self._selector.unregister(stream.sock)
        else:
            self._selector.modify(stream.sock, events, stream)
        stream.events = events

    def _loop(self):
        self._selector.register(self._wake_r, selectors.EVENT_READ, "wake")
        self._selector.register(self._listener, selectors.EVENT_READ, "listen")
        emulator = self._emulator
        while True:
            read, write = selectors.EVENT_READ, selectors.EVENT_WRITE
            full = self._active is not None and len(self._active.out) >= _HIGH
            self._watch(emulator, (0 if full else read) | (write if emulator.out else 0))
            behind = len(emulator.out) >= _HIGH
            for c in self._clients:
                # Every PDU can make a reply, so a client that does not take
                # them is not read either.
                held = c.imported and not c.closing and (behind or len(c.out) >= _HIGH)
                wanted = 0 if held else read
                self._watch(c, wanted | (write if c.out else 0))
            deadlines = [c.deadline for c in self._clients if c.deadline is not None]
            deadlines += [t for c in self._clients if not c.closing for t in c.old.values()]
            timeout = max(0, min(deadlines) - time.monotonic()) if deadlines else None
            for key, events in self._selector.select(timeout):
                if key.data == "wake":
                    return
                if key.data == "listen":
                    self._accept()
                elif key.data is emulator:
                    if events & write and not emulator.flush():
                        return
                    if events & read:
                        if not emulator.fill():
                            return
                        self._from_emulator()
                elif key.data in self._clients:
                    self._client_events(key.data, events)
            now = time.monotonic()
            for c in list(self._clients):
                if c.old and not c.closing:
                    self._answer_old(c, now)
                if c.deadline is not None and now >= c.deadline:
                    if c.gone_until is not None and not c.closing:
                        self._close_soon(c)  # it is quiet, or it had its time
                    else:
                        self._remove(c)

    def _accept(self):
        try:
            sock, _ = self._listener.accept()
        except OSError:
            return
        if len([c for c in self._clients if not c.imported]) >= _PENDING_CLIENTS:
            sock.close()
            return
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._clients.append(_Client(sock))

    def _client_events(self, c, events):
        if events & selectors.EVENT_WRITE:
            if not c.flush():
                self._remove(c)
                return
            if c.closing and not c.out:
                self._half_close(c)
        if events & selectors.EVENT_READ:
            if not c.fill():
                self._remove(c)
                return
            if c.closing:
                c.inbuf.clear()
                return
            if c.gone_until is not None:
                self._linger(c)
            try:
                self._from_client(c)
            except ProtocolError as e:
                self._report("usbip: closing a client that sent %s" % e)
                self._remove(c)

    def _close_soon(self, c):
        """Closes c after it has taken what waits for it."""
        c.closing = True
        c.deadline = time.monotonic() + _CLOSING_S
        c.inbuf.clear()
        if not c.flush():
            self._remove(c)
        elif not c.out:
            self._half_close(c)

    def _half_close(self, c):
        """A close with unread input would reset the connection and could lose
        what was just sent. So end our side, and wait for the client's end."""
        try:
            c.sock.shutdown(socket.SHUT_WR)
        except OSError:
            self._remove(c)

    def _remove(self, c):
        if c not in self._clients:
            return
        self._watch(c, 0)
        self._clients.remove(c)
        c.sock.close()
        if c is self._active:
            self._client_gone()

    def _client_gone(self):
        c, self._active = self._active, None
        self._report("usbip: the client left; longest control transfer %.3f s" % c.longest)
        if self._conn is not None:
            self._retries = 0
            # Ends every open transfer of it, and gives the next client a
            # device like a new one.
            self._reset()

    def _reset(self):
        """A bus reset and, after it, the enumeration again."""
        self._to_emulator(struct.pack("<cB", b"R", self._conn))
        self._enumerate()

    # ---- the emulator ----

    def _to_emulator(self, body):
        self._emulator.out += struct.pack("<I", len(body)) + body

    def _submit(self, ep, flags, packet_size, length, setup=b"", data=b""):
        self._next_id += 1
        self._to_emulator(struct.pack("<cBIBBHI8s", b"S", self._conn, self._next_id & 0xFFFFFFFF, ep, flags,
                                      packet_size, length, setup) + data)
        return self._next_id & 0xFFFFFFFF

    def _from_emulator(self):
        buf = self._emulator.inbuf
        while len(buf) >= 4:
            size = int.from_bytes(buf[:4], "little")
            if size < 2 or size > MAX_LENGTH + 64:
                raise ProtocolError("a message of %d bytes from the emulator" % size)
            if len(buf) < 4 + size:
                break
            message = bytes(buf[4:4 + size])
            del buf[:4 + size]
            kind, conn = message[:1], message[1]
            if kind == b"A":
                self._conn = conn
                self._device = None
                self._retries = 0
                self._enumerate()
            elif kind == b"X":
                self._gone()
            elif kind == b"C" and len(message) >= 11:
                transfer, status, actual = struct.unpack_from("<IBI", message, 2)
                self._complete(transfer, status, actual, message[11:])
            else:
                raise ProtocolError("an unknown message from the emulator")

    def _gone(self):
        self._conn = self._device = self._enumeration = self._enum_id = None
        c = self._active
        if c is not None:
            self._active = None
            c.urbs.clear()
            c.seqs.clear()
            self._report("usbip: the badge is gone (restart or detach); longest control transfer %.3f s" % c.longest)
            c.gone_until = time.monotonic() + _CLOSING_S
            self._linger(c)
            if not c.flush():
                self._remove(c)

    def _linger(self, c):
        """The badge of c is gone. c stays for another quiet moment."""
        c.deadline = min(time.monotonic() + _QUIET_S, c.gone_until)

    def _complete(self, transfer, status, actual, data):
        if transfer == self._enum_id:
            self._enum_id = None
            took = time.monotonic() - self._enum_start
            self.longest_enumeration = max(self.longest_enumeration, took)
            self._step((status, data))
            return
        c = self._active
        urb = c.urbs.pop(transfer, None) if c is not None else None
        if urb is None:
            return  # of a client that left, or after a reset
        del c.seqs[urb.seq]
        c.bytes -= urb.length
        if urb.control:
            c.longest = max(c.longest, time.monotonic() - urb.start)
        if status == _GONE and urb.unlink is None and not urb.control:
            c.late.add(urb.seq)  # see _cmd_submit
            return
        if urb.unlink is not None and status in (_UNLINKED, _GONE):
            # No RET_SUBMIT for an URB whose unlink succeeded.
            c.out += _RET_UN.pack(_RET_UNLINK, urb.unlink, 0, 0, 0, -errno.ECONNRESET)
        else:
            self._ret_submit(c, urb, status, actual, data)
            if urb.unlink is not None:  # it was over before the cancel
                c.out += _RET_UN.pack(_RET_UNLINK, urb.unlink, 0, 0, 0, 0)
        if not c.flush():
            self._remove(c)

    def _ret_submit(self, c, urb, status, actual, data):
        actual = min(actual, urb.length)
        if status == _OK:
            code = -errno.EREMOTEIO if urb.flags & _SHORT_NOT_OK and urb.direction_in and actual < urb.length else 0
        elif status == _STALL:
            code = -errno.EPIPE
        elif status == _GONE:
            code = -errno.ESHUTDOWN
        elif status == _UNLINKED:
            code = -errno.ECONNRESET
        elif urb.direction_in and actual == urb.length:
            code = -errno.EOVERFLOW  # the badge sent more than was asked for
        else:
            code = -errno.EPROTO
        if urb.direction_in:
            data = data[:actual]
            actual = len(data)
        else:
            data = b""
        c.out += _RET.pack(_RET_SUBMIT, urb.seq, 0, 0, 0, code, actual, 0, 0, 0)
        c.out += data

    # ---- the enumeration ----

    def _enumerate(self):
        self._device = self._enum_id = None
        self._enumeration = self._steps()
        self._step(None)

    def _step(self, result):
        if self._enumeration is None:
            return
        try:
            setup, length = self._enumeration.send(result)
        except StopIteration as done:
            self._enumeration = None
            d = self._device = done.value
            self._report("usbip: the badge is ready: %s %s, serial %s, bus id %s; longest control transfer %.3f s"
                         % (d.manufacturer, d.name, d.serial, BUSID, self.longest_enumeration))
            return
        except _Gone:
            self._enumeration = None  # its 'X' follows
            return
        except ProtocolError as e:
            self._enumeration = None
            again = self._retries < _RETRIES
            self._report("usbip: cannot enumerate the badge (%s); %s" % (
                e, "trying again after a bus reset" if again else "it is not offered until it restarts"))
            if again:
                self._retries += 1
                self._reset()
            return
        self._enum_start = time.monotonic()
        self._enum_id = self._submit(setup[0] & 0x80, 0, 64, length, setup)

    def _steps(self):
        def control(request_type, request, value, index, length):
            status, data = yield struct.pack("<BBHHH", request_type, request, value, index, length), length
            if status == _GONE:
                raise _Gone
            if status != _OK:
                raise ProtocolError("request %#x of value %#x failed with %d" % (request, value, status))
            return data

        descriptor = yield from control(0x80, 6, 0x0100, 0, 18)
        yield from control(0x00, 5, 1, 0, 0)  # SET_ADDRESS
        head = yield from control(0x80, 6, 0x0200, 0, 9)
        if len(head) < 9:
            raise ProtocolError("a short configuration descriptor")
        config = yield from control(0x80, 6, 0x0200, 0, struct.unpack_from("<H", head, 2)[0])
        device = Device(descriptor, config)
        languages = yield from control(0x80, 6, 0x0300, 0, 255)
        language = struct.unpack_from("<H", languages, 2)[0] if len(languages) >= 4 else 0x0409
        strings = []
        for index in device.string_indices:
            text = ""
            if index:
                raw = yield from control(0x80, 6, 0x0300 | index, language, 255)
                text = raw[2:].decode("utf-16-le", "replace")
                text = "".join(ch for ch in text if ch.isprintable())
            strings.append(text)
        device.manufacturer, device.name, device.serial = strings
        return device

    # ---- the client ----

    def _from_client(self, c):
        if not c.imported:
            self._request(c)
        if c.imported:
            while len(c.inbuf) >= _HEADER.size and c in self._clients and not c.closing:
                if not self._pdu(c):
                    break

    def _request(self, c):
        if len(c.inbuf) < 8:
            return
        version, code, _ = struct.unpack_from(">HHI", c.inbuf)
        if version != VERSION:
            raise ProtocolError("version %#x" % version)
        if code == _REQ_DEVLIST:
            d = self._device
            c.out += _op(_REP_DEVLIST, _ST_OK) + struct.pack(">I", d is not None)
            if d is not None:
                c.out += d.record() + b"".join(i + b"\0" for i in d.interfaces)
            self._close_soon(c)
        elif code == _REQ_IMPORT:
            if len(c.inbuf) < 40:
                return
            busid = bytes(c.inbuf[8:40]).split(b"\0")[0]
            del c.inbuf[:40]
            status = (_ST_NODEV if busid != BUSID.encode() or self._device is None
                      else _ST_BUSY if self._active is not None else _ST_OK)
            c.out += _op(_REP_IMPORT, status)
            if status != _ST_OK:
                self._close_soon(c)
                return
            c.out += self._device.record()
            c.imported = True
            c.deadline = None
            self._active = c
            self._report("usbip: a client imported %s" % BUSID)
            if not c.flush():
                self._remove(c)
        else:
            raise ProtocolError("request %#x" % code)

    def _pdu(self, c):
        """Handles the first PDU of c.inbuf, if it is whole."""
        command, seq, devid, direction, ep, flags, length, _start, packets, _interval, setup = \
            _HEADER.unpack_from(c.inbuf)
        if command not in (_CMD_SUBMIT, _CMD_UNLINK) or devid != DEVID or direction > 1 or ep > 15:
            raise ProtocolError("a bad header (command %d, device %#x, direction %d, endpoint %d)"
                                % (command, devid, direction, ep))
        if command == _CMD_UNLINK:
            del c.inbuf[:_HEADER.size]
            self._unlink(c, seq, flags)  # the field is unlink_seqnum
            return True
        direction_in = direction == 1
        iso = 0 if packets in _NOT_ISO else packets
        if iso > _MAX_ISO or length > MAX_LENGTH and not direction_in:
            raise ProtocolError("a transfer of %d bytes and %d packets" % (length, iso))
        payload = 0 if direction_in else length
        need = _HEADER.size + payload + 16 * iso
        if len(c.inbuf) < need:
            return False
        data = bytes(c.inbuf[_HEADER.size:_HEADER.size + payload])
        del c.inbuf[:need]
        self._cmd_submit(c, seq, ep, direction_in, flags, length, setup, data, iso)
        return True

    def _cmd_submit(self, c, seq, ep, direction_in, flags, length, setup, data, iso):
        if seq in c.seqs or seq in c.late:
            raise ProtocolError("seqnum %d twice" % seq)
        c.last = seq
        cancelled = seq in c.answered
        # Submits come in rising order, so those before this one never come.
        c.answered = {v for v in c.answered if 0 < (v - seq) % (1 << 32) < 1 << 31}
        if cancelled:
            # Its cancel is answered, so only this ends it for Linux.
            c.out += _RET.pack(_RET_SUBMIT, seq, 0, 0, 0, -errno.ECONNRESET, 0, 0, 0, 0)
            if not c.flush():
                self._remove(c)
            return
        c.old.pop(seq, None)
        unlink = c.early.pop(seq, None)
        if unlink is not None:  # cancelled before it came: nobody gets it
            self._ret_unlink(c, unlink, -errno.ECONNRESET)
            return
        if len(c.urbs) >= MAX_OPEN or c.bytes + (length if length <= MAX_LENGTH else 0) > MAX_BYTES:
            raise ProtocolError("too many open transfers")
        code = 0
        address = ep | (0x80 if direction_in else 0)
        if c.gone_until is not None:
            if ep:
                c.late.add(seq)
                return
            code = -errno.ESHUTDOWN
        elif iso:
            code = -errno.EINVAL  # isochronous transfers are not served
        elif length > MAX_LENGTH:
            code = -errno.EINVAL
        elif ep == 0:
            in_setup = bool(setup[0] & 0x80)
            if struct.unpack_from("<H", setup, 6)[0] != length or length and in_setup != direction_in:
                code = -errno.EINVAL
            direction_in, address, packet_size = in_setup, setup[0] & 0x80, self._device.ep0_size
        else:
            packet_size = self._device.endpoints.get(address, 0)
            if not 1 <= packet_size <= 64:
                code = -errno.ENOENT
        if code:
            c.out += _RET.pack(_RET_SUBMIT, seq, 0, 0, 0, code, 0, 0, 0, 0)
            if not c.flush():
                self._remove(c)
            return
        zero = 1 if flags & _ZERO_PACKET and not direction_in and ep else 0
        transfer = self._submit(address, zero, packet_size, length, setup if ep == 0 else b"", data)
        c.urbs[transfer] = _Urb(seq, ep, direction_in, length, flags, time.monotonic())
        c.seqs[seq] = transfer
        c.bytes += length

    def _ret_unlink(self, c, seq, code):
        c.out += _RET_UN.pack(_RET_UNLINK, seq, 0, 0, 0, code)
        if not c.flush():
            self._remove(c)

    def _answer_old(self, c, now):
        """Answers the cancels whose transfer belongs to an earlier connection.
        vhci_hcd keeps a transfer that was open when its connection ended until
        something cancels it. If the port is attached again by then, the cancel
        comes here, before any transfer. Without an answer the canceller waits
        forever. The hub worker can wait for the canceller, and then it hangs
        too. The request of usb-storage for the number of units does this. Linux
        cancels it after 10 s. Such a cancel after the first transfer of the new
        connection does not come here: _unlink answers it at once with status 0,
        and Linux gives the transfer back.
        If the transfer comes after all, _cmd_submit ends it without the badge."""
        for victim in [v for v, until in c.old.items() if now >= until]:
            del c.old[victim]
            c.answered.add(victim)
            self._ret_unlink(c, c.early.pop(victim), -errno.ECONNRESET)
            if c not in self._clients:
                return

    def _unlink(self, c, seq, victim):
        if victim in c.late:
            c.late.remove(victim)
            self._ret_unlink(c, seq, -errno.ECONNRESET)
            return
        transfer = c.seqs.get(victim)
        if transfer is None and (c.last is None or 0 < (victim - c.last) % (1 << 32) < 1 << 31):
            # vhci_tx_loop() of Linux can send an unlink before the submit that
            # it cancels. The answer waits for the submit: until Linux sends
            # that, it can take the answer for one to a finished transfer, and
            # the transfer would never end.
            if victim in c.early or victim in c.answered:  # Linux cancels a transfer once
                raise ProtocolError("a second unlink of seqnum %d before its submit" % victim)
            if len(c.early) + len(c.answered) >= MAX_OPEN:
                raise ProtocolError("too many unlinks before their submits")
            c.early[victim] = seq
            if c.last is None:
                c.old[victim] = time.monotonic() + _OLD_S
            return
        urb = c.urbs.get(transfer)
        if urb is None or urb.unlink is not None:
            # Over already, and its RET_SUBMIT is on the way or there.
            self._ret_unlink(c, seq, 0)
            return
        urb.unlink = seq  # answered when the emulator ends the transfer
        self._to_emulator(struct.pack("<cBI", b"K", self._conn, transfer))

# SPDX-License-Identifier: Apache-2.0
"""Unit tests of usbip.py, with the emulator's end of its socket and the USB/IP
client played by the test. No emulator and no kernel."""

import errno
import select
import socket
import struct
import threading
import time
import unittest
from unittest import mock

import usbip

# Every byte value, and a pattern that shows a lost, repeated or moved piece.
DATA = bytes((i ^ i >> 8) & 255 for i in range(120 << 10))

SERIAL = "EEEEEEEEEEEE2350"
DEVICE = bytes.fromhex("12010002ef0201408a2e011100010102 0301".replace(" ", ""))


def _interface(number, endpoints, kind, subclass, protocol):
    return bytes((9, 4, number, 0, endpoints, kind, subclass, protocol, 0))


def _endpoint(address, attributes, size):
    return struct.pack("<BBBBHB", 7, 5, address, attributes, size, 1)


def _config():
    body = (bytes((8, 0x0B, 0, 2, 2, 2, 0, 0)) + _interface(0, 1, 2, 2, 0) + bytes.fromhex("0524002001 0524010001 04240202"
            "052406 0001".replace(" ", "")) + _endpoint(0x81, 3, 8) + _interface(1, 2, 10, 0, 0) + _endpoint(2, 2, 64)
            + _endpoint(0x82, 2, 64) + _interface(2, 2, 8, 6, 0x50) + _endpoint(3, 2, 64) + _endpoint(0x83, 2, 64))
    return struct.pack("<BBHBBBBB", 9, 2, 9 + len(body), 3, 1, 0, 0x80, 125) + body


CONFIG = _config()
STRINGS = {0: struct.pack("<BBH", 4, 3, 0x0409)}
for _i, _s in enumerate(("Pimoroni", "Pimoroni Tufty 2350 MicroPython", SERIAL), 1):
    STRINGS[_i] = bytes((2 + 2 * len(_s), 3)) + _s.encode("utf-16-le")


def recv_exact(sock, n):
    data = bytearray()
    while len(data) < n:
        piece = sock.recv(n - len(data))
        if not piece:
            raise EOFError("closed after %d of %d bytes" % (len(data), n))
        data += piece
    return bytes(data)


class Emulator:
    """The emulator's end of the socket."""

    def __init__(self, sock):
        self.sock = sock
        sock.settimeout(20)
        self.conn = 0
        self.ids = []  # of every transfer submitted
        self.requests = []  # (bmRequestType, bRequest, wValue) of each control transfer

    def send(self, body, piece=1 << 20):
        data = struct.pack("<I", len(body)) + body
        for at in range(0, len(data), piece):
            self.sock.sendall(data[at:at + piece])

    def receive(self):
        """The next message: (type, conn, fields)."""
        size = struct.unpack("<I", recv_exact(self.sock, 4))[0]
        body = recv_exact(self.sock, size)
        if body[:1] == b"S":
            ident, ep, flags, mps, length, setup = struct.unpack_from("<IBBHI8s", body, 2)
            self.ids.append(ident)
            return "S", body[1], {"id": ident, "ep": ep, "flags": flags, "mps": mps, "length": length,
                                  "setup": setup, "data": body[22:]}
        if body[:1] == b"K":
            return "K", body[1], {"id": struct.unpack_from("<I", body, 2)[0]}
        return body[:1].decode(), body[1], {}

    def complete(self, ident, status=0, data=b"", actual=None, conn=None, piece=1 << 20):
        self.send(b"C" + bytes((self.conn if conn is None else conn,)) +
                  struct.pack("<IBI", ident, status, len(data) if actual is None else actual) + data, piece)

    def submit(self):
        kind, conn, s = self.receive()
        assert kind == "S" and conn == self.conn, (kind, conn, s)
        return s

    def answer(self):
        """Answers one control transfer of the enumeration."""
        s = self.submit()
        request_type, request, value, index, length = struct.unpack("<BBHHH", s["setup"])
        self.requests.append((request_type, request, value))
        table = {0x0100: DEVICE, 0x0200: CONFIG}
        table.update({0x0300 | i: s_ for i, s_ in STRINGS.items()})
        if request == 6:
            self.complete(s["id"], 0, table[value][:length])
        else:
            self.complete(s["id"])

    def enumerate(self, attach=True):
        if attach:
            self.conn += 1
            self.send(b"A" + bytes((self.conn,)))
        for _ in range(8):
            self.answer()

    def detach(self):
        self.send(b"X" + bytes((self.conn,)))


class Client:
    def __init__(self, port, rcvbuf=None):
        self.sock = socket.socket()
        if rcvbuf:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
        self.sock.settimeout(20)
        self.sock.connect(("127.0.0.1", port))
        self.seq = 0

    def close(self):
        self.sock.close()

    def request(self, code, rest=b"", version=0x0111):
        self.sock.sendall(struct.pack(">HHI", version, code, 0) + rest)

    def reply(self):
        return struct.unpack(">HHI", recv_exact(self.sock, 8))

    def record(self):
        r = recv_exact(self.sock, 312)
        return {"path": r[:256].rstrip(b"\0"), "busid": r[256:288].rstrip(b"\0"),
                **dict(zip(("busnum", "devnum", "speed", "vendor", "product", "bcd"),
                           struct.unpack_from(">IIIHHH", r, 288))),
                "class": r[306:309], "configuration": r[309], "configurations": r[310], "interfaces": r[311]}

    def import_(self, busid=b"1-1"):
        self.request(0x8003, busid.ljust(32, b"\0"))
        version, code, status = self.reply()
        assert (version, code) == (0x0111, 3)
        return status, self.record() if not status else None

    def pdu(self, command, seq, direction, ep, rest, data=b""):
        return struct.pack(">IIIII", command, seq, usbip.DEVID, direction, ep) + rest + data

    def submit_pdu(self, ep, direction_in, length, data=b"", setup=bytes(8), flags=0, packets=0, seq=None):
        if seq is None:
            self.seq = (self.seq + 1) % (1 << 32)
            seq = self.seq
        return seq, self.pdu(1, seq, int(direction_in), ep,
                             struct.pack(">IIIII8s", flags, length, 0, packets, 0, setup), data)

    def submit(self, *a, **k):
        seq, pdu = self.submit_pdu(*a, **k)
        self.sock.sendall(pdu)
        return seq

    def control(self, request_type, request, value, index, length, data=b""):
        setup = struct.pack("<BBHHH", request_type, request, value, index, length)
        return self.submit(0, bool(request_type & 0x80 and length), length, data, setup)

    def unlink(self, victim):
        self.seq = (self.seq + 1) % (1 << 32)
        self.sock.sendall(self.pdu(2, self.seq, 0, 0, struct.pack(">I24x", victim)))
        return self.seq

    def finished(self):
        """The seqnum of a transfer that is over: the server refuses it."""
        seq = self.submit(5, True, 64)
        assert self.ret()[:3] == (3, seq, -errno.ENOENT)
        return seq

    def ret(self, direction_in=False):
        """The next reply: (command, seq, status, actual, data)."""
        head = recv_exact(self.sock, 48)
        command, seq, devid, direction, ep, status, actual = struct.unpack_from(">IIIIIiI", head)
        assert (devid, direction, ep) == (0, 0, 0)
        data = recv_exact(self.sock, actual) if command == 3 and direction_in else b""
        return command, seq, status, actual, data

    def closed(self):
        try:
            return self.sock.recv(1) == b""
        except ConnectionResetError:
            return True


class UsbIpTest(unittest.TestCase):
    def setUp(self):
        self.old_wait(3600)  # no test depends on the speed of the computer
        self.lines = []
        self.usb = usbip.UsbIp(0, report=self.lines.append)
        self.emu = Emulator(self.usb._child.dup())
        self.usb.started()
        self.clients = []
        self.addCleanup(self.shut)

    def old_wait(self, seconds):
        patch = mock.patch.object(usbip, "_OLD_S", seconds)
        patch.start()
        self.addCleanup(patch.stop)

    def shut(self):
        for c in self.clients:
            c.close()
        self.emu.sock.close()
        self.usb.close()

    def client(self, **k):
        c = Client(self.usb.port, **k)
        self.clients.append(c)
        return c

    def wait(self, what, done, seconds=20):
        end = time.monotonic() + seconds
        while not done():
            self.assertLess(time.monotonic(), end, "no " + what)
            time.sleep(0.01)

    def ready(self, n=1):
        self.wait("offer of the device", lambda: sum("the badge is ready" in line for line in self.lines) >= n)

    def imported(self, **k):
        self.emu.enumerate()
        self.ready()
        c = self.client(**k)
        status, _ = c.import_()
        self.assertEqual(status, 0)
        return c

    def devices(self):
        c = self.client()
        c.request(0x8005)
        self.assertEqual(c.reply(), (0x0111, 5, 0))
        n = struct.unpack(">I", recv_exact(c.sock, 4))[0]
        found = []
        for _ in range(n):
            record = c.record()
            record["triples"] = [recv_exact(c.sock, 4) for _ in range(record["interfaces"])]
            found.append(record)
        self.assertTrue(c.closed())
        return found

    # ---- listening, enumeration and the handshake ----

    def test_listens_on_localhost_only(self):
        self.assertEqual(self.usb.address, "127.0.0.1")
        self.assertEqual(self.usb._listener.getsockname()[0], "127.0.0.1")

    def test_device_is_offered_after_the_enumeration(self):
        self.assertEqual(self.devices(), [])
        self.emu.conn = 1
        self.emu.send(b"A\x01")
        for _ in range(3):
            self.emu.answer()
        self.assertEqual(self.devices(), [])
        c = self.client()
        self.assertEqual(c.import_()[0], 4)
        for _ in range(5):
            self.emu.answer()
        self.ready()
        self.assertEqual(self.emu.requests[:3], [(0x80, 6, 0x0100), (0, 5, 1), (0x80, 6, 0x0200)])
        self.assertNotIn((0, 9), [r[:2] for r in self.emu.requests])  # SET_CONFIGURATION is the kernel's
        (d,) = self.devices()
        self.assertEqual((d["busid"], d["busnum"], d["devnum"], d["speed"]), (b"1-1", 1, 2, 2))
        self.assertEqual((d["vendor"], d["product"], d["bcd"]), (0x2E8A, 0x1101, 0x0100))
        self.assertEqual((d["class"], d["configuration"], d["interfaces"]), (b"\xef\x02\x01", 1, 3))
        self.assertEqual(d["triples"], [b"\x02\x02\x00\x00", b"\x0a\x00\x00\x00", b"\x08\x06\x50\x00"])
        self.assertIn(SERIAL, self.lines[-1])

    def test_import_answers(self):
        self.emu.enumerate()
        self.ready()
        c = self.client()
        self.assertEqual(c.import_(b"2-1")[0], 4)
        self.assertTrue(c.closed())
        first = self.client()
        status, record = first.import_()
        self.assertEqual((status, record["busid"], record["vendor"]), (0, b"1-1", 0x2E8A))
        second = self.client()
        self.assertEqual(second.import_()[0], 2)
        self.assertTrue(second.closed())
        self.assertEqual(len(self.devices()), 1)

    def test_request_in_pieces(self):
        self.emu.enumerate()
        self.ready()
        c = self.client()
        request = struct.pack(">HHI", 0x0111, 0x8003, 0) + b"1-1".ljust(32, b"\0")
        for i in range(len(request)):
            c.sock.sendall(request[i:i + 1])
            time.sleep(0.001)
        self.assertEqual(c.reply(), (0x0111, 3, 0))

    # ---- transfers ----

    def test_control_transfers(self):
        c = self.imported()
        seq = c.control(0x00, 9, 1, 0, 0)
        s = self.emu.submit()
        self.assertEqual((s["ep"], s["length"], s["setup"][:4], s["mps"]), (0, 0, bytes((0, 9, 1, 0)), 64))
        self.emu.complete(s["id"])
        self.assertEqual(c.ret(), (3, seq, 0, 0, b""))
        seq = c.control(0x80, 6, 0x0100, 0, 64)
        s = self.emu.submit()
        self.assertEqual((s["ep"], s["length"]), (0x80, 64))
        self.emu.complete(s["id"], 0, DEVICE)
        self.assertEqual(c.ret(True), (3, seq, 0, 18, DEVICE))
        seq = c.control(0x21, 0x20, 0, 0, 7, b"1234567")
        s = self.emu.submit()
        self.assertEqual((s["ep"], s["data"]), (0, b"1234567"))
        self.emu.complete(s["id"], 0, actual=7)
        self.assertEqual(c.ret(), (3, seq, 0, 7, b""))

    def test_statuses(self):
        c = self.imported()
        cases = [  # ep, in, length, flags, emulator status, data, expected status, actual
            (3, True, 64, 0, 1, b"", -errno.EPIPE, 0),
            (3, True, 4, 0, 4, b"abcd", -errno.EOVERFLOW, 4),
            (3, True, 64, 0, 4, b"ab", -errno.EPROTO, 2),
            (2, False, 4, 0, 4, b"", -errno.EPROTO, 0),
            (3, True, 64, 1, 0, b"ab", -errno.EREMOTEIO, 2),
            (3, True, 2, 1, 0, b"ab", 0, 2),
            (3, True, 64, 0, 0, b"ab", 0, 2),
            (3, True, 2, 0, 0, b"abcdef", 0, 2),  # never more than was asked for
        ]
        for ep, direction_in, length, flags, status, data, code, actual in cases:
            seq = c.submit(ep, direction_in, length, b"" if direction_in else b"x" * length, flags=flags)
            self.emu.complete(self.emu.submit()["id"], status, data)
            got = c.ret(direction_in)
            self.assertEqual(got[:4], (3, seq, code, actual), (ep, direction_in, status, data))
            self.assertEqual(got[4], data[:actual] if direction_in else b"")

    def test_endpoint_sizes_and_zero_packet_flag(self):
        c = self.imported()
        for ep, direction_in, address, mps in ((1, True, 0x81, 8), (2, False, 2, 64), (3, True, 0x83, 64)):
            c.submit(ep, direction_in, 8, b"" if direction_in else b"x" * 8, flags=0x40)
            s = self.emu.submit()
            self.assertEqual((s["ep"], s["mps"], s["flags"]), (address, mps, 0 if direction_in else 1))
        c.submit(2, False, 1, b"x")
        self.assertEqual(self.emu.submit()["flags"], 0)

    def test_large_transfers_in_pieces(self):
        c = self.imported()
        out = c.submit_pdu(3, False, len(DATA), DATA)
        sender = threading.Thread(target=lambda: [c.sock.sendall(out[1][i:i + 977])
                                                  for i in range(0, len(out[1]), 977)])
        sender.start()
        s = self.emu.submit()
        sender.join()
        self.assertEqual((s["ep"], s["length"]), (3, len(DATA)))
        self.assertTrue(s["data"] == DATA, "OUT data differs")
        self.emu.complete(s["id"], 0, actual=len(DATA), piece=3)
        self.assertEqual(c.ret(), (3, out[0], 0, len(DATA), b""))
        seq = c.submit(3, True, len(DATA))
        s = self.emu.submit()
        answer = threading.Thread(target=self.emu.complete, args=(s["id"], 0, DATA), kwargs={"piece": 1021})
        answer.start()
        got = c.ret(True)
        answer.join()
        self.assertEqual(got[:4], (3, seq, 0, len(DATA)))
        self.assertTrue(got[4] == DATA, "IN data differs")

    def test_client_that_does_not_read_loses_nothing(self):
        high = mock.patch.object(usbip, "_HIGH", 1 << 20)
        high.start()
        self.addCleanup(high.stop)
        c = self.imported(rcvbuf=4096)
        self.usb._active.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 16)
        n = 40
        seqs = [c.submit(3, True, len(DATA)) for _ in range(n)]
        subs = [self.emu.submit() for _ in range(n)]
        done = []

        def answer():
            for i, s in enumerate(subs):
                self.emu.complete(s["id"], 0, bytes((i,)) + DATA[1:])
                done.append(i)

        sender = threading.Thread(target=answer)
        sender.start()
        time.sleep(1.5)
        # The badge is held back, and the server keeps only so much.
        self.assertLess(len(done), n)
        self.assertLess(len(self.usb._active.out), usbip._HIGH + 2 * len(DATA))
        for i, seq in enumerate(seqs):
            got = c.ret(True)
            self.assertEqual(got[:4], (3, seq, 0, len(DATA)))
            self.assertTrue(got[4] == bytes((i,)) + DATA[1:], "data %d differs" % i)
        sender.join()

    def test_server_reads_the_emulator_while_it_writes_to_it(self):
        c = self.imported()
        n = 60
        first = c.submit(3, True, len(DATA))
        in_id = self.emu.submit()["id"]
        data = b"".join(c.submit_pdu(2, False, len(DATA), DATA)[1] for _ in range(n))
        sender = threading.Thread(target=c.sock.sendall, args=(data,))
        sender.start()
        time.sleep(0.5)  # the server now waits to write to the emulator
        self.emu.sock.settimeout(5)
        self.emu.complete(in_id, 0, DATA)
        got = c.ret(True)
        self.assertEqual(got[:2], (3, first))
        for _ in range(n):
            self.assertTrue(self.emu.submit()["data"] == DATA)
        sender.join()

    def test_a_stuck_emulator_bounds_what_is_read(self):
        c = self.imported()
        data = c.submit_pdu(2, False, len(DATA), DATA)[1]
        c.sock.settimeout(2)
        sent = 0
        with self.assertRaises(socket.timeout):
            for _ in range(200):
                c.seq += 1
                c.sock.sendall(data[:4] + struct.pack(">I", c.seq) + data[8:])
                sent += 1
        self.assertLess(len(self.usb._emulator.out), usbip._HIGH + 2 * len(data) + 2 * usbip._CHUNK)

    # ---- unlink ----

    def test_unlink_before_and_during(self):
        c = self.imported()
        for partial in (b"", b"abc"):
            seq = c.submit(3, True, 64)
            s = self.emu.submit()
            unlink = c.unlink(seq)
            self.assertEqual(self.emu.receive()[::2], ("K", {"id": s["id"]}))
            self.emu.complete(s["id"], 2, partial)
            self.assertEqual(c.ret(), (4, unlink, -errno.ECONNRESET, 0, b""))
        # No RET_SUBMIT follows: the next reply is that of the next transfer.
        seq = c.submit(3, True, 64)
        self.emu.complete(self.emu.submit()["id"], 0, b"next")
        self.assertEqual(c.ret(True), (3, seq, 0, 4, b"next"))

    def test_unlink_after_completion(self):
        c = self.imported()
        seq = c.submit(3, True, 64)
        self.emu.complete(self.emu.submit()["id"], 0, b"ab")
        self.assertEqual(c.ret(True)[:2], (3, seq))
        unlink = c.unlink(seq)
        self.assertEqual(c.ret(), (4, unlink, 0, 0, b""))
        c.finished()
        unknown = c.unlink(unlink)  # before the last one, and never a transfer
        self.assertEqual(c.ret(), (4, unknown, 0, 0, b""))

    def test_unlink_that_crosses_the_completion(self):
        c = self.imported()
        seq = c.submit(3, True, 64)
        s = self.emu.submit()
        unlink = c.unlink(seq)
        self.assertEqual(self.emu.receive()[0], "K")
        self.emu.complete(s["id"], 0, b"ab")  # it was over before the cancel
        self.assertEqual(c.ret(True), (3, seq, 0, 2, b"ab"))
        self.assertEqual(c.ret(), (4, unlink, 0, 0, b""))

    # The seqnums of the next tests are those of Linux: the submit takes one,
    # then the unlink takes the next, and the unlink is sent first.

    def early(self, c, *a, **k):
        """Sends the unlink of a transfer, then the transfer. Returns the
        unlink's seqnum. There must be no answer in between."""
        victim, pdu = c.submit_pdu(*a, **k)
        unlink = c.unlink(victim)
        self.assertEqual(select.select([c.sock], [], [], 0.1)[0], [], "an answer before the submit")
        c.sock.sendall(pdu)
        return unlink

    def test_unlink_before_its_submit(self):
        c = self.imported()
        for a, k in (
                ((3, True, 64), {}),
                ((2, False, 4, b"abcd"), {}),
                ((0, True, 18), {"setup": struct.pack("<BBHHH", 0x80, 6, 0x100, 0, 18)}),
                ((0, False, 7, b"1234567"), {"setup": struct.pack("<BBHHH", 0x21, 0x20, 0, 0, 7)}),
                ((5, True, 64), {}),  # these two would be refused
                ((3, True, 64, bytes(32)), {"packets": 2})):
            with self.subTest(a=a):
                unlink = self.early(c, *a, **k)
                self.assertEqual(c.ret(), (4, unlink, -errno.ECONNRESET, 0, b""))
                # The next message to the emulator and the next reply are those
                # of the next transfer.
                seq = c.submit(3, True, 33)
                s = self.emu.submit()
                self.assertEqual((s["ep"], s["length"]), (0x83, 33))
                self.emu.complete(s["id"], 0, b"next")
                self.assertEqual(c.ret(True), (3, seq, 0, 4, b"next"))

    def test_unlinks_before_their_submits_with_others_between(self):
        c = self.imported()
        first, first_pdu = c.submit_pdu(3, True, 64)
        second, second_pdu = c.submit_pdu(3, True, 64)
        unlinks = [c.unlink(first), c.unlink(second)]
        c.sock.sendall(first_pdu)
        self.assertEqual(c.ret()[:3], (4, unlinks[0], -errno.ECONNRESET))
        c.sock.sendall(second_pdu)
        self.assertEqual(c.ret()[:3], (4, unlinks[1], -errno.ECONNRESET))
        again = c.unlink(first)  # answered, so it is over
        self.assertEqual(c.ret()[:3], (4, again, 0))

    def test_unlink_before_its_submit_where_the_seqnums_wrap(self):
        self.emu.enumerate()
        # Linux goes on counting for a new client, so the first one can be high.
        for n, start in enumerate((0xFFFFFFFA, 0x7FFFFFFA, 0x90000000), 1):
            with self.subTest(start=start):
                self.ready(n)
                c = self.client()
                self.assertEqual(c.import_()[0], 0)
                c.seq = start
                unlink = self.early(c, 3, True, 64)
                self.assertEqual(c.ret()[:3], (4, unlink, -errno.ECONNRESET))
                done = c.finished()
                for _ in range(4):
                    unlink = self.early(c, 3, True, 64)
                    self.assertEqual(c.ret()[:3], (4, unlink, -errno.ECONNRESET))
                again = c.unlink(done)  # from before the wrap, and over
                self.assertEqual(c.ret()[:3], (4, again, 0))
                c.close()
                self.assertEqual(self.emu.receive()[0], "R")  # and no transfer before it
                self.emu.enumerate(attach=False)

    def test_unlink_of_a_transfer_that_is_open_for_2_to_the_31_seqnums(self):
        c = self.imported()
        c.seq = 0x90000000
        seq = c.submit(3, True, 64)
        s = self.emu.submit()
        c.seq = 0x20000000  # more than 2**31 later
        c.finished()
        unlink = c.unlink(seq)
        self.assertEqual(self.emu.receive(), ("K", self.emu.conn, {"id": s["id"]}))
        self.emu.complete(s["id"], usbip._UNLINKED)
        self.assertEqual(c.ret()[:3], (4, unlink, -errno.ECONNRESET))

    def test_unlink_before_its_submit_does_not_open_a_transfer(self):
        c = self.imported()
        for _ in range(usbip.MAX_OPEN):
            c.submit(3, True, 1)
            self.emu.submit()
        victim, pdu = c.submit_pdu(3, True, 1)
        unlink = c.unlink(victim)
        c.sock.sendall(pdu)
        self.assertEqual(c.ret()[:3], (4, unlink, -errno.ECONNRESET))

    # vhci_hcd cancels a transfer of an earlier connection on the new one. The
    # transfer never comes. setUp makes the server wait for an hour, and a test
    # that needs its answer sets a short wait.

    def new_connection(self):
        """A client with two open transfers leaves and comes back. Returns the
        new connection and the seqnums of the two."""
        c = self.imported()
        first = c.control(0xA1, 0xFE, 0, 2, 1)
        self.emu.submit()
        second = c.submit(3, True, 64)
        self.emu.submit()
        c.close()
        self.assertEqual(self.emu.receive()[0], "R")
        self.emu.enumerate(attach=False)
        self.ready(2)
        new = self.client()
        self.assertEqual(new.import_()[0], 0)
        new.seq = c.seq
        return new, first, second

    def goes_on(self, c):
        """The next message to the emulator and the next reply are those of the
        next transfer."""
        seq = c.submit(3, True, 33)
        s = self.emu.submit()
        self.assertEqual((s["ep"], s["length"]), (0x83, 33))
        self.emu.complete(s["id"], 0, b"next")
        self.assertEqual(c.ret(True), (3, seq, 0, 4, b"next"))

    def test_unlink_of_an_earlier_connection(self):
        self.old_wait(0.2)
        c, first, second = self.new_connection()
        # The status says that the transfer did not finish.
        for unlink in [c.unlink(first), c.unlink(second)]:
            self.assertEqual(c.ret()[:3], (4, unlink, -errno.ECONNRESET))
        self.goes_on(c)

    def test_unlink_before_any_submit_waits(self):
        c, first, second = self.new_connection()
        c.unlink(first)
        c.unlink(second)
        # A server that answers at once does not keep them.
        self.wait("kept unlinks", lambda: set(self.usb._active.early) == {first, second})
        self.assertEqual(select.select([c.sock], [], [], 0.1)[0], [], "an answer without a wait")

    def test_submit_after_its_unlink_was_answered(self):
        self.old_wait(0)
        c = self.imported()
        for a, k in (
                ((3, True, 64), {}),
                ((2, False, 4, b"abcd"), {}),
                ((0, True, 18), {"setup": struct.pack("<BBHHH", 0x80, 6, 0x100, 0, 18)})):
            with self.subTest(a=a):
                victim, pdu = c.submit_pdu(*a, **k)
                unlink = c.unlink(victim)
                self.assertEqual(c.ret(), (4, unlink, -errno.ECONNRESET, 0, b""))
                c.sock.sendall(pdu)
                self.assertEqual(c.ret(), (3, victim, -errno.ECONNRESET, 0, b""))
                self.goes_on(c)
                c.close()  # only the first transfers of a connection can be so late
                self.assertEqual(self.emu.receive()[0], "R")
                self.emu.enumerate(attach=False)
                self.wait("offer", lambda: self.usb._device is not None and self.usb._active is None)
                c = self.client()
                self.assertEqual(c.import_()[0], 0)

    def test_unlink_and_submit_at_the_start_of_a_connection(self):
        self.old_wait(0.2)
        c = self.imported()
        victim, pdu = c.submit_pdu(3, True, 64)
        c.seq += 1
        c.sock.sendall(c.pdu(2, c.seq, 0, 0, struct.pack(">I24x", victim)) + pdu)
        self.assertEqual(c.ret()[:3], (4, c.seq, -errno.ECONNRESET))
        time.sleep(0.3)  # the server set its limit before that answer
        self.goes_on(c)
        self.assertFalse(self.usb.failed)

    def test_unlink_after_a_transfer_waits_for_its_submit(self):
        self.old_wait(0)  # a server that does not wait for the submit answers at once
        c = self.imported()
        c.finished()
        victim, pdu = c.submit_pdu(3, True, 64)
        unlink = c.unlink(victim)
        c.finished()  # its reply is the next one
        c.sock.sendall(pdu)
        self.assertEqual(c.ret()[:3], (4, unlink, -errno.ECONNRESET))

    # ---- the badge goes away, the client goes away ----

    def test_badge_gone_with_open_transfers(self):
        c = self.imported()
        seq = c.submit(3, True, 64)
        other = c.submit(2, False, 4, b"abcd")
        first, second = self.emu.submit(), self.emu.submit()
        unlink = c.unlink(other)
        self.emu.receive()
        self.emu.complete(first["id"], 3)
        self.emu.complete(second["id"], 3)
        self.emu.detach()
        # The bulk transfer that was open gets no answer.
        self.assertEqual(c.ret()[:3], (4, unlink, -errno.ECONNRESET))
        self.assertTrue(c.closed())
        self.assertEqual(self.devices(), [])
        self.emu.enumerate()
        self.ready(2)
        again = self.client()
        self.assertEqual(again.import_()[0], 0)
        seq = again.submit(3, True, 64)
        s = self.emu.submit()
        self.emu.complete(first["id"], 0, b"old", conn=1)  # late, of the last connection
        self.emu.complete(s["id"], 0, b"new")
        self.assertEqual(again.ret(True), (3, seq, 0, 3, b"new"))
        self.assertEqual(self.emu.ids, sorted(set(self.emu.ids)))

    def test_a_gone_badge_fails_open_control_transfers_only(self):
        c = self.imported()
        control = c.control(0x21, 0x22, 0, 0, 0)
        bulk = c.submit(3, True, 64)
        first, second = self.emu.submit(), self.emu.submit()
        self.emu.complete(first["id"], 3)
        self.emu.complete(second["id"], 3)
        self.emu.detach()
        self.assertEqual(c.ret()[:3], (3, control, -errno.ESHUTDOWN))
        unlink = c.unlink(bulk)
        self.assertEqual(c.ret()[:3], (4, unlink, -errno.ECONNRESET))
        self.assertTrue(c.closed())

    def test_late_transfers_of_a_gone_badge_are_taken_until_the_client_is_quiet(self):
        with mock.patch.object(usbip, "_QUIET_S", 0.5):
            c = self.imported()
            self.emu.detach()
            self.wait("end of the badge", lambda: any("the badge is gone" in line for line in self.lines))
            # Longer than the quiet time in all: each transfer starts it again.
            # A RET_SUBMIT would be read in the place of the RET_UNLINK.
            for _ in range(4):
                time.sleep(0.2)
                seq = c.submit(3, True, 64)
                control = c.control(0x21, 0x22, 0, 0, 0)
                self.assertEqual(c.ret()[:3], (3, control, -errno.ESHUTDOWN))
                unlink = c.unlink(seq)
                self.assertEqual(c.ret()[:3], (4, unlink, -errno.ECONNRESET))
                unlink = c.unlink(seq)
                self.assertEqual(c.ret()[:3], (4, unlink, 0))
            quiet = time.monotonic()
            self.assertTrue(c.closed())
            self.assertGreater(time.monotonic() - quiet, 0.3)
            self.emu.sock.settimeout(0.2)
            with self.assertRaises(TimeoutError):
                self.emu.receive()  # none of them reached the emulator

    def test_unlink_before_its_submit_with_a_gone_badge(self):
        c = self.imported()
        done = c.finished()
        victim, pdu = c.submit_pdu(3, True, 64)
        unlink = c.unlink(victim)
        other = c.unlink(done)  # its answer shows that the server has both
        self.assertEqual(c.ret()[:3], (4, other, 0))
        self.emu.detach()
        self.wait("end of the badge", lambda: any("the badge is gone" in line for line in self.lines))
        c.sock.sendall(pdu)
        self.assertEqual(c.ret()[:3], (4, unlink, -errno.ECONNRESET))
        for a in ((3, True, 64), (2, False, 4, b"abcd"), (0, False, 0)):
            unlink = self.early(c, *a)
            self.assertEqual(c.ret()[:3], (4, unlink, -errno.ECONNRESET))
        again = c.unlink(victim)  # answered, so it is over
        self.assertEqual(c.ret()[:3], (4, again, 0))
        self.assertTrue(c.closed())
        self.emu.sock.settimeout(0.2)
        with self.assertRaises(TimeoutError):
            self.emu.receive()  # none of them reached the emulator

    def test_a_client_of_a_gone_badge_that_goes_on_is_closed(self):
        with mock.patch.object(usbip, "_QUIET_S", 0.5), mock.patch.object(usbip, "_CLOSING_S", 1):
            c = self.imported()
            self.emu.detach()
            end = time.monotonic() + 10
            try:
                while not select.select([c.sock], [], [], 0.05)[0]:
                    self.assertLess(time.monotonic(), end, "the connection stays")
                    c.submit(3, True, 64)
                self.assertTrue(c.closed())
            except ConnectionError:
                pass

    def test_the_client_of_a_gone_badge_can_still_send_after_the_end(self):
        with mock.patch.object(usbip, "_QUIET_S", 0.2):
            c = self.imported()
            self.emu.detach()
            self.assertEqual(c.sock.recv(1), b"")
            # A socket that the server had closed would answer the first of
            # these with a reset, and the second would then fail.
            for _ in range(2):
                c.submit(3, True, 64)
                time.sleep(0.2)
            self.assertEqual(c.sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR), 0)

    def test_an_unanswered_seqnum_used_again_closes_the_client(self):
        with mock.patch.object(usbip, "_QUIET_S", 3):
            c = self.imported()
            seq = c.submit(3, True, 64)
            self.emu.complete(self.emu.submit()["id"], 3)
            self.emu.detach()
            self.wait("end of the badge", lambda: any("the badge is gone" in line for line in self.lines))
            c.submit(3, True, 64, seq=seq)
            self.assertTrue(c.closed())
            self.wait("refusal", lambda: any("seqnum %d twice" % seq in line for line in self.lines))

    def test_badge_gone_during_the_enumeration(self):
        self.emu.conn = 1
        self.emu.send(b"A\x01")
        s = self.emu.submit()
        self.emu.complete(s["id"], 3)
        self.emu.detach()
        self.emu.enumerate()
        self.ready()
        self.assertEqual(len(self.devices()), 1)
        self.assertEqual([line for line in self.lines if "enumerate" in line], [])

    def fail_enumeration(self):
        """The first request of an enumeration stalls."""
        self.emu.complete(self.emu.submit()["id"], 1)

    def test_a_failed_enumeration_is_tried_again(self):
        self.emu.conn = 1
        self.emu.send(b"A\x01")
        for _ in range(usbip._RETRIES):
            self.fail_enumeration()
            self.assertEqual(self.emu.receive()[:2], ("R", 1))
        self.emu.enumerate(attach=False)
        self.ready()
        self.assertEqual(len(self.devices()), 1)

    def test_a_failed_enumeration_is_given_up(self):
        self.emu.conn = 1
        self.emu.send(b"A\x01")
        for _ in range(usbip._RETRIES):
            self.fail_enumeration()
            self.assertEqual(self.emu.receive()[0], "R")
        self.fail_enumeration()
        self.wait("end of the tries", lambda: any("not offered" in line for line in self.lines))
        self.emu.sock.settimeout(0.5)
        with self.assertRaises(TimeoutError):
            self.emu.receive()
        self.emu.sock.settimeout(20)
        self.assertEqual(self.devices(), [])
        # A badge that restarts gets all its tries again.
        self.emu.detach()
        self.emu.conn += 1
        self.emu.send(b"A" + bytes((self.emu.conn,)))
        self.fail_enumeration()
        self.assertEqual(self.emu.receive()[0], "R")
        self.emu.enumerate(attach=False)
        self.ready()

    def test_replies_that_are_not_taken_are_bounded(self):
        high = mock.patch.object(usbip, "_HIGH", 1 << 16)
        high.start()
        self.addCleanup(high.stop)
        c = self.imported(rcvbuf=4096)
        self.usb._active.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 16)
        victim = c.finished()
        n = 100_000
        data = b"".join(c.pdu(2, seq, 0, 0, struct.pack(">I24x", victim)) for seq in range(1, n + 1))
        sender = threading.Thread(target=c.sock.sendall, args=(data,))
        sender.start()
        time.sleep(1.5)
        self.assertTrue(sender.is_alive(), "the server took all of it")
        self.assertLess(len(self.usb._active.out), usbip._HIGH + 2 * usbip._CHUNK)
        for seq in range(1, n + 1):
            self.assertEqual(c.ret()[:2], (4, seq))
        sender.join()

    def test_a_client_that_writes_and_reads_in_turn(self):
        high = mock.patch.object(usbip, "_HIGH", 1 << 10)
        high.start()
        self.addCleanup(high.stop)
        c = self.imported()
        victim = c.finished()
        for _ in range(100):
            seqs = [c.unlink(victim) for _ in range(200)]
            self.assertEqual([c.ret()[1] for _ in seqs], seqs)

    def test_finished_transfers_do_not_count(self):
        c = self.imported()
        for _ in range(usbip.MAX_BYTES // usbip.MAX_LENGTH + 2):
            seq = c.submit(3, True, usbip.MAX_LENGTH)
            self.emu.complete(self.emu.submit()["id"], 0, b"x")
            self.assertEqual(c.ret(True), (3, seq, 0, 1, b"x"))

    def test_client_gone_with_open_transfers(self):
        c = self.imported()
        c.submit(3, True, 64)
        c.submit(2, False, 4, b"abcd")
        first, second = self.emu.submit(), self.emu.submit()
        c.close()
        self.assertEqual(self.emu.receive()[:2], ("R", 1))
        self.emu.complete(first["id"], 3)
        self.emu.complete(second["id"], 3)
        self.assertEqual(self.devices(), [])
        self.emu.enumerate(attach=False)  # no 'A' after a bus reset
        self.ready(2)
        again = self.client()
        self.assertEqual(again.import_()[0], 0)
        seq = again.submit(3, True, 64)
        self.emu.complete(self.emu.submit()["id"], 0, b"ab")
        self.assertEqual(again.ret(True), (3, seq, 0, 2, b"ab"))
        self.assertEqual(self.emu.ids, sorted(set(self.emu.ids)))

    def test_several_clients_in_turn(self):
        self.emu.enumerate()
        for n in range(1, 6):
            self.ready(n)
            c = self.client()
            self.assertEqual(c.import_()[0], 0)
            seq = c.control(0x00, 9, 1, 0, 0)
            self.emu.complete(self.emu.submit()["id"])
            self.assertEqual(c.ret()[:3], (3, seq, 0))
            c.close()
            self.assertEqual(self.emu.receive()[0], "R")
            self.emu.enumerate(attach=False)

    def test_client_that_half_closes(self):
        c = self.imported()
        c.sock.shutdown(socket.SHUT_WR)
        self.assertEqual(self.emu.receive()[0], "R")
        self.assertTrue(c.closed())

    # ---- bad input ----

    def bad(self, send):
        """An imported client that sends this is closed, and the badge gets a
        bus reset and nothing else."""
        c = self.imported()
        send(c)
        self.assertEqual(self.emu.receive()[0], "R")
        self.assertTrue(c.closed())
        self.emu.enumerate(attach=False)
        self.ready(2)

    def test_bad_command(self):
        self.bad(lambda c: c.sock.sendall(c.pdu(7, 1, 0, 0, bytes(28))))

    def test_bad_device_id(self):
        self.bad(lambda c: c.sock.sendall(struct.pack(">IIIII", 1, 1, 5, 0, 0) + bytes(28)))

    def test_too_long_out_transfer(self):
        self.bad(lambda c: c.submit(2, False, usbip.MAX_LENGTH + 1))

    def test_seqnum_used_twice(self):
        def send(c):
            seq = c.submit(3, True, 64)
            self.emu.submit()
            c.submit(3, True, 64, seq=seq)
        self.bad(send)

    def test_too_many_open_transfers(self):
        def send(c):
            for _ in range(usbip.MAX_OPEN):
                c.submit(3, True, 1)
                self.emu.submit()
            c.submit(3, True, 1)
        self.bad(send)

    def test_too_many_unlinks_before_their_submits(self):
        def send(c):
            done = c.finished()
            for i in range(usbip.MAX_OPEN):
                c.unlink(1000 + i)
            other = c.unlink(done)
            self.assertEqual(c.ret()[:3], (4, other, 0))  # so many are allowed
            c.unlink(1000 + usbip.MAX_OPEN)
        self.bad(send)

    def test_too_many_answered_unlinks_without_their_submits(self):
        self.old_wait(0)

        def send(c):
            for i in range(usbip.MAX_OPEN):
                unlink = c.unlink(1000 + i)
                self.assertEqual(c.ret()[:3], (4, unlink, -errno.ECONNRESET))
            c.unlink(1000 + usbip.MAX_OPEN)
        self.bad(send)

    def test_answered_unlinks_do_not_count_after_a_later_submit(self):
        self.old_wait(0)
        c = self.imported()
        for i in range(usbip.MAX_OPEN):
            unlink = c.unlink(1000 + i)
            self.assertEqual(c.ret()[:3], (4, unlink, -errno.ECONNRESET))
        c.seq = 2000
        c.finished()
        c.unlink(3000)  # one more is allowed
        self.goes_on(c)

    def test_second_unlink_before_the_submit(self):
        def send(c):
            c.unlink(1000)
            c.unlink(1000)
        self.bad(send)

    def test_bytes_of_open_transfers(self):
        def send(c):
            for _ in range(usbip.MAX_BYTES // usbip.MAX_LENGTH):
                c.submit(3, True, usbip.MAX_LENGTH)
                self.emu.submit()
            c.submit(3, True, usbip.MAX_LENGTH)
        self.bad(send)

    def test_refused_transfers(self):
        c = self.imported()
        for code, seq in (
                (-errno.EINVAL, c.submit(3, True, 64, packets=2, data=bytes(32))),  # isochronous
                (-errno.ENOENT, c.submit(5, True, 64)),
                (-errno.EINVAL, c.submit(3, True, usbip.MAX_LENGTH + 1)),
                (-errno.EINVAL, c.submit(0, True, 8, setup=struct.pack("<BBHHH", 0x80, 6, 0x100, 0, 18))),
                (-errno.EINVAL, c.submit(0, False, 4, b"abcd", setup=struct.pack("<BBHHH", 0x80, 6, 0x100, 0, 4)))):
            self.assertEqual(c.ret()[:4], (3, seq, code, 0))
        seq = c.submit(3, True, 64)  # the client goes on, and nothing reached the badge
        self.emu.complete(self.emu.submit()["id"], 0, b"ok")
        self.assertEqual(c.ret(True), (3, seq, 0, 2, b"ok"))

    def test_bad_requests(self):
        self.emu.enumerate()
        self.ready()
        for send in (lambda c: c.request(0x8005, version=0x0106), lambda c: c.request(0x8999),
                     lambda c: c.sock.sendall(b"GET / HTTP/1.1\r\n\r\n")):
            c = self.client()
            send(c)
            self.assertTrue(c.closed())
        c = self.client()
        c.sock.sendall(b"\x01\x11")
        c.close()
        self.assertEqual(len(self.devices()), 1)

    def test_clients_that_say_nothing(self):
        with mock.patch.object(usbip, "_REQUEST_S", 1):
            idle = [self.client() for _ in range(usbip._PENDING_CLIENTS)]
            one_too_many = self.client()
            self.assertTrue(one_too_many.closed())
            for c in idle:
                self.assertTrue(c.closed())
        self.assertEqual(self.devices(), [])

    # ---- the emulator ----

    def test_emulator_gone(self):
        c = self.imported()
        self.emu.sock.close()
        self.usb._thread.join(10)
        self.assertFalse(self.usb._thread.is_alive())
        self.assertTrue(c.closed())
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", self.usb.port), 5).close()
        self.assertFalse(self.usb.failed)

    def test_an_unknown_message_is_a_failure(self):
        self.emu.send(b"Z\x01")
        self.usb._thread.join(10)
        self.assertTrue(self.usb.failed)

    def test_close_ends_the_server(self):
        self.imported()
        self.usb.close()
        self.assertFalse(self.usb._thread.is_alive())
        self.emu.sock.settimeout(5)
        self.assertEqual(self.emu.sock.recv(1), b"")

    def test_longest_control_transfer_is_reported(self):
        c = self.imported()
        c.control(0x00, 9, 1, 0, 0)
        s = self.emu.submit()
        time.sleep(0.3)
        self.emu.complete(s["id"])
        c.ret()
        c.close()
        self.wait("report", lambda: any("the client left" in line for line in self.lines))
        line = next(line for line in self.lines if "the client left" in line)
        self.assertGreaterEqual(float(line.split()[-2]), 0.3)


if __name__ == "__main__":
    unittest.main()

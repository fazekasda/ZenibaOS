# SPDX-License-Identifier: Apache-2.0
"""The deterministic fake clock and port of _netfake (N05b): the clock moves
only when told and wraps at 2^32, the port keeps bytes in order, accepts a
partial write when full and fails one operation on request."""
import _netfake as nf

from harness import check, finish

nf.reset()  # start

# Clock.
check(nf.now() == 0, "clock starts at 0")
nf.advance(1500)
check(nf.now() == 1500, "advance moves the clock")
check(nf.now() == 1500, "the clock does not move by itself")
nf.set(0xFFFFFF00)
t0 = nf.now()
nf.advance(0x200)
check(nf.now() == 0x100, "advance wraps at 2^32")
check(nf.elapsed(t0) == 0x200, "elapsed is wrap safe")
check(nf.elapsed(nf.now() + 10) == -10, "elapsed is negative for a future time")
nf.set(0)
check(nf.elapsed(0x80000000) == -0x80000000, "elapsed at half range")
check(nf.elapsed(0x80000001) == 0x7FFFFFFF, "elapsed one past half range")

# Port: device to peer.
check(nf.pending() == (0, 0), "port starts empty")
check(nf.write(b"hello") == 5, "write accepts what fits")
check(nf.pending() == (5, 0), "tx holds the write")
check(nf.peer_recv(3) == b"hel", "peer receives in order")
check(nf.peer_recv(64) == b"lo", "peer receives the rest")
check(nf.peer_recv(64) == b"", "empty tx gives no bytes")
check(nf.write(b"") == 0, "zero-length write")

# Port: full ring and wraparound.
data = bytes(range(nf.CAP + 10))
check(nf.write(data) == nf.CAP, "write into a full ring is partial")
check(nf.write(b"x") == 0, "full ring accepts nothing")
check(nf.peer_recv(nf.CAP) == data[:nf.CAP], "partial write kept the accepted bytes")
for i in range(3):
    chunk = bytes((i * 40 + j) & 0xFF for j in range(40))
    nf.write(chunk)
    got = nf.peer_recv(40)
    if got != chunk:
        break
check(got == chunk, "ring wraps without loss")

# Port: peer to device.
check(nf.peer_send(b"abcdef") == 6, "peer sends")
check(nf.read(2) == b"ab", "device reads in order")
check(nf.read(64) == b"cdef", "device reads the rest")
check(nf.read(64) == b"", "empty rx gives no bytes")
check(nf.peer_send(data) == nf.CAP, "peer send into a full ring is partial")
check(nf.read(nf.CAP) == data[:nf.CAP], "device reads a full ring")

# Port: injected failures.
nf.fail_next(110)
try:
    nf.write(b"z")
    err = None
except OSError as e:
    err = e.errno
check(err == 110, "armed write fails with its error")
check(nf.pending() == (0, 0), "failed write moves nothing")
check(nf.write(b"z") == 1, "failure is used once")
nf.peer_send(b"q")
nf.fail_next(104)
try:
    nf.read(1)
    err = None
except OSError as e:
    err = e.errno
check(err == 104, "armed read fails with its error")
check(nf.read(1) == b"q", "failed read moves nothing")

# Reset.
nf.write(b"left")
nf.advance(7)
nf.reset()
check(nf.now() == 0 and nf.pending() == (0, 0), "reset clears clock and port")
try:
    nf.defect(99)
    bad = False
except ValueError:
    bad = True
check(bad, "unknown defect refused")
finish("fake")

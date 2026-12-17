# SPDX-License-Identifier: Apache-2.0
"""N34 fixture: the trust anchor reader firmware/net/trust.c.

  micropython trust.py

Runs on the nettrust unix port and must end with "trust: ok". The anchor
bytes are synthetic: they have the outer shape of a certificate and no real
key, name or signature.
"""
import os
import sys
import vfs

import _zttest as z

ROOT = "/system"
ENOENT, EIO = 2, 5

_failed = []
_count = 0


def check(cond, name):
    global _count
    _count += 1
    if not cond:
        _failed.append(name)
    print("%s %s" % ("ok  " if cond else "FAIL", name))


def finish():
    if _failed or not _count:
        print("trust: FAILED %d of %d checks" % (len(_failed), _count))
        sys.exit(1)
    print("trust: ok")


# ---- synthetic DER -------------------------------------------------------------


def length(n, form=0):
    """DER length; form > 0 forces a long form of that many bytes."""
    if form == 0 and n < 0x80:
        return bytes([n])
    k = form or (1 if n < 0x100 else 2)
    return bytes([0x80 | k]) + n.to_bytes(k, "big")


def tl(tag, body, form=0):
    return bytes([tag]) + length(len(body), form) + body


def cert(size=None, form=0):
    """A certificate shape, padded so the whole encoding is size bytes."""
    alg = tl(0x30, tl(0x06, b"\x2a\x86\x48\xce\x3d\x04\x03\x02"))
    sig = tl(0x03, b"\x00" + b"\x5a" * 16)

    def build(pad):
        tbs = tl(0x30, tl(0x02, b"\x01") + tl(0x04, b"\x11" * pad), form)
        return tl(0x30, tbs + alg + sig, form)

    if size is None:
        return build(40)
    pad = max(0, size - len(build(0)))
    while len(build(pad)) > size and pad:
        pad -= 1
    while len(build(pad)) < size:
        pad += 1
    out = build(pad)
    assert len(out) == size, (len(out), size)
    return out


PEM = b"-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n"


# ---- volumes --------------------------------------------------------------------


class RamDev:
    def __init__(self, blocks=256):
        self.data = bytearray(blocks * 512)

    def readblocks(self, n, buf):
        buf[:] = self.data[n * 512:n * 512 + len(buf)]

    def writeblocks(self, n, buf):
        self.data[n * 512:n * 512 + len(buf)] = buf

    def ioctl(self, op, arg):
        if op == 4:
            return len(self.data) // 512
        if op == 5:
            return 512
        return 0


def unmount_all():
    for path in (ROOT, "/other"):
        try:
            vfs.umount(path)
        except OSError:
            pass


def fresh_fat():
    unmount_all()
    dev = RamDev()
    vfs.VfsFat.mkfs(dev)
    fs = vfs.VfsFat(dev)
    vfs.mount(fs, ROOT)
    return fs


def put(data, name="ca.der"):
    with open(ROOT + "/" + name, "wb") as f:
        f.write(data)


def wiped():
    der, gen = z.storage()
    return der == bytes(len(der)) and gen == 0


def load_result():
    return z.load()[0]


# ---- a scripted VFS -----------------------------------------------------------


class Script:
    def __init__(self, **kw):
        self.chunk = None
        self.read_ret = None
        self.read_exc = None
        self.close_exc = None
        self.open_exc = None
        self.stat_exc = None
        self.stat_ret = None   # replaces the stat tuple if set
        self.size = None       # replaces the stat size if set
        self.on_read = None    # called before each readinto
        for k, v in kw.items():
            setattr(self, k, v)


class ScriptFile:
    def __init__(self, fs, name):
        self.fs, self.name, self.pos, self.closes = fs, name, 0, 0
        fs.files.append(self)

    def readinto(self, buf):
        s = self.fs.script
        if s.on_read:
            s.on_read()
        if s.read_exc:
            raise s.read_exc
        data = self.fs.data[self.name]
        n = min(len(buf), len(data) - self.pos)
        if s.chunk is not None:
            n = min(n, s.chunk)
        buf[:n] = data[self.pos:self.pos + n]
        self.pos += n
        return n if s.read_ret is None else s.read_ret(len(buf))

    def close(self):
        self.closes += 1
        if self.fs.script.close_exc:
            raise self.fs.script.close_exc


class ScriptVfs:
    def __init__(self):
        self.data = {}
        self.files = []
        self.opened = []
        self.script = Script()

    def mount(self, readonly, mkfs):
        pass

    def umount(self):
        pass

    def stat(self, name):
        if not name.startswith("/"):
            raise OSError(EIO)
        s = self.script
        if s.stat_exc:
            raise s.stat_exc
        if s.stat_ret is not None:
            return s.stat_ret
        if name not in self.data:
            raise OSError(ENOENT)
        size = len(self.data[name]) if s.size is None else s.size
        return (0x8000, 0, 0, 0, 0, 0, size, 0, 0, 0)

    def open(self, name, mode):
        if not name.startswith("/") or mode != "rb":
            raise OSError(EIO)
        self.opened.append(name)
        if self.script.open_exc:
            raise self.script.open_exc
        if name not in self.data:
            raise OSError(ENOENT)
        return ScriptFile(self, name)

    def rename(self, a, b):
        raise OSError(EIO)


def closes(fs):
    return [f.closes for f in fs.files]


ZMAX = z.MAX

check(sys.implementation._build == "zeniba-nettrust", "runs on the nettrust port")

# ---- clock gate ---------------------------------------------------------------

check(z.clock(2025) == z.OK and z.clock(2099) == z.OK and z.clock(2200) == z.OK, "clock: 2025 and later pass")
check(z.clock(2024) == z.CLOCK, "clock: 2024 is unset")
check(z.clock(2021) == z.CLOCK, "clock: the reset year 2021 is unset")
check(z.clock(0) == z.CLOCK and z.clock(-1) == z.CLOCK and z.clock(1970) == z.CLOCK, "clock: 0, -1 and 1970 are unset")

# ---- shape and form --------------------------------------------------------------

good = cert()
check(z.shape(good) == z.OK, "shape: a certificate shape")
check(z.shape(cert(form=2)) == z.OK, "shape: non-minimal two-byte lengths, as Mbed TLS takes them")
check(z.shape(cert(form=1)) == z.OK, "shape: non-minimal one-byte lengths")
check(z.shape(cert(form=4)) == z.OK, "shape: four-byte lengths")
check(z.shape(cert(form=0)[:-1]) == z.INVALID, "shape: one byte short")
check(z.shape(good + b"\x00") == z.OK and z.shape(good + b"junk") == z.OK, "shape: bytes after the certificate are ignored, as Mbed TLS does")
short_outer = good[:1] + bytes([good[1] - 1]) + good[2:]
check(z.shape(short_outer) == z.INVALID, "shape: an outer length one short of the parts")
check(z.shape(b"") == z.INVALID and z.shape(b"\x30") == z.INVALID and z.shape(b"\x30\x00") == z.INVALID,
      "shape: empty, a lone tag and an empty SEQUENCE")
check(z.shape(b"\x31" + good[1:]) == z.INVALID, "shape: SET instead of SEQUENCE")
check(z.shape(b"\x30\x80" + good[2:] + b"\x00\x00") == z.INVALID, "shape: indefinite length")
check(z.shape(b"\x30\x85\x00\x00\x00\x00\x05" + b"\x00" * 5) == z.INVALID, "shape: a five-byte length")
alg = tl(0x30, tl(0x06, b"\x2a"))
sig = tl(0x03, b"\x00")
tbs = tl(0x30, b"")
check(z.shape(tl(0x30, tbs + alg + sig)) == z.OK, "shape: the three parts, minimal")
check(z.shape(tl(0x30, tbs + alg)) == z.INVALID, "shape: no signature")
check(z.shape(tl(0x30, tbs + alg + tl(0x04, b"\x00"))) == z.INVALID, "shape: OCTET STRING signature")
check(z.shape(tl(0x30, tbs + alg + sig + sig)) == z.INVALID, "shape: a fourth element")
check(z.shape(tl(0x30, tbs + alg + sig)[:2] + b"\x30\x7f") == z.INVALID, "shape: an inner length past the end")
check(z.form(good) == z.DER and z.form(PEM) == z.PEM, "form: DER and PEM")
check(z.form(b"x" * 10 + b"-----BEGIN X") == z.PEM, "form: the tag anywhere before a NUL is PEM")
check(z.form(b"\x00-----BEGIN CERTIFICATE-----") == z.DER, "form: the tag after a NUL is DER")
check(z.form(b"-----BEGIN") == z.DER, "form: an incomplete tag is DER")
check(z.form(b"") == z.NONE, "form: empty")
check(z.nulls() == (z.EINVAL, z.EINVAL, 0, z.INVALID), "NULL arguments")

# ---- no volume ---------------------------------------------------------------------

unmount_all()
z.fill(0xAA)
check(load_result() == z.ENODEV, "load without a volume: ENODEV")
check(wiped(), "a failed load erases old content")
check(z.current() == z.MISSING, "nothing loaded: MISSING")

# ---- FAT ---------------------------------------------------------------------------

fs = fresh_fat()
check(load_result() == z.ENODEV, "a mounted FAT that is not attached: ENODEV")
check(z.attach(fs) == z.OK, "attach the public FAT")
r = z.load()
check(r[:2] == (z.MISSING, ENOENT) and r[3] == b"", "no ca.der: MISSING with ENOENT")

put(good)
r = z.load()
check(r == (z.OK, 0, z.DER, good, len(good)), "a DER anchor loads")
check(z.current() == z.OK, "the loaded anchor is current")
der, gen = z.storage()
check(der[len(good):] == bytes(len(der) - len(good)) and gen != 0, "nothing after the anchor's bytes")

for size, want in (ZMAX - 1, z.OK), (ZMAX, z.OK), (ZMAX + 1, z.TOO_LARGE), (5000, z.TOO_LARGE):
    data = cert(size)
    put(data)
    z.fill(0x55)
    r = z.load()
    if want == z.OK:
        check(r == (z.OK, 0, z.DER, data, size), "a %d byte anchor loads" % size)
    else:
        check(r[:2] == (want, 0) and wiped(), "a %d byte anchor: TOO_LARGE, nothing kept" % size)

put(b"")
check(z.load()[:2] == (z.INVALID, 0) and wiped(), "an empty file: INVALID")
put(good + b"\x00")
check(z.load() == (z.OK, 0, z.DER, good + b"\x00", len(good) + 1), "a trailing byte loads, kept for Mbed TLS")
put(good[:-3])
check(z.load()[0] == z.INVALID and wiped(), "a truncated anchor: INVALID")
put(b"\x00" * 300)
check(z.load()[0] == z.INVALID, "zeros: INVALID")
put(b"\x00-----BEGIN CERTIFICATE-----")
check(z.load()[0] == z.INVALID, "PEM text after a NUL is DER and INVALID")
put(PEM)
r = z.load()
check(r == (z.OK, 0, z.PEM, PEM, len(PEM) + 1), "PEM loads, with the terminating NUL counted")
check(z.storage()[0][len(PEM)] == 0, "the PEM terminator is NUL")
pem_max = b"-----BEGIN " + b"A" * (ZMAX - 11)
put(pem_max)
r = z.load()
check(r[0] == z.OK and r[4] == ZMAX + 1 and z.storage()[0][ZMAX] == 0, "a 4,096 byte PEM keeps its NUL")
z.clear()
check(wiped() and z.current() == z.MISSING, "clear erases the anchor")

os.remove(ROOT + "/ca.der")
os.mkdir(ROOT + "/ca.der")
r = z.load()
check(r[0] != z.OK and wiped(), "ca.der as a directory fails (%d, errno %d)" % r[:2])
os.rmdir(ROOT + "/ca.der")

# The volume's current directory must not redirect the read.
put(good)
os.mkdir(ROOT + "/sub")
put(PEM, "sub/ca.der")
os.chdir(ROOT + "/sub")
os.chdir("/")
check(z.load()[3] == good, "after chdir: the root ca.der loads")
os.chdir(ROOT + "/sub")
check(z.load()[3] == good, "inside the subdirectory: the root ca.der loads")
os.chdir("/")

# ---- ownership and changes --------------------------------------------------------

check(z.load()[0] == z.OK and z.current() == z.OK, "loaded")
z.detach()
check(z.current() == z.ESTALE, "detach makes the anchor stale")
check(z.attach(fs) == z.OK, "reattach the same object")
check(z.current() == z.ESTALE, "a reattached volume still needs a reload")
other = good[:-1] + b"\x5b"
put(other)
check(z.load()[3] == other and z.current() == z.OK, "the reload takes the changed file")

check(z.hold() == 0, "a profile transaction holds the slot")
check(load_result() == z.EBUSY, "load during a profile transaction: EBUSY")
check(z.current() == z.MISSING, "the failed load forgot the anchor")
z.release()
check(load_result() == z.OK, "load after the transaction ends")
check(z.hold() == 0, "the load ended its transaction")
z.release()

vfs.umount(ROOT)
check(load_result() == z.ENODEV, "unmounted without detach: ENODEV")
dev2 = RamDev()
vfs.VfsFat.mkfs(dev2)
fs2 = vfs.VfsFat(dev2)
vfs.mount(fs2, ROOT)
put(good)
check(load_result() == z.ENODEV, "another FAT at /system: ENODEV")
vfs.umount(ROOT)
vfs.mount(fs, "/other")
check(load_result() == z.ENODEV, "the attached FAT at another path: ENODEV")
vfs.umount("/other")
vfs.mount(fs, ROOT)
check(load_result() == z.OK, "the attached FAT back at /system loads")
z.detach()
check(load_result() == z.ENODEV, "after detach: ENODEV")
vfs.umount(ROOT)

# ---- scripted VFS -------------------------------------------------------------------

sv = ScriptVfs()
vfs.mount(sv, ROOT)
check(z.attach(sv) == 0, "attach a scripted VFS")
sv.data["/ca.der"] = good
check(z.load()[0] == z.OK and sv.opened[-1] == "/ca.der", "the reader opens /ca.der from the volume root")
sv.script = Script(chunk=1)
check(z.load()[3] == good, "reads of one byte are repeated")
big = cert(ZMAX)
sv.data["/ca.der"] = big
sv.script = Script(chunk=100)
check(z.load()[3] == big, "reads of 100 bytes reach 4,096 bytes")
sv.data["/ca.der"] = good
sv.script = Script(size=len(good) - 1)
check(z.load()[:2] == (z.CHANGED, 0) and wiped(), "the file grew after the stat: CHANGED")
sv.script = Script(size=len(good) + 1)
check(z.load()[:2] == (z.CHANGED, 0) and wiped(), "the file shrank after the stat: CHANGED")
sv.data["/ca.der"] = big + b"\x00"
sv.script = Script(size=ZMAX)
check(z.load()[0] == z.CHANGED and wiped(), "a 4,096 byte stat over 4,097 bytes: CHANGED")
sv.data["/ca.der"] = big
sv.script = Script(size=ZMAX + 1)
n = len(sv.opened)
check(z.load()[0] == z.TOO_LARGE and len(sv.opened) == n, "an oversized stat opens nothing")
sv.script = Script(size=1 << 40)
check(z.load()[0] == z.TOO_LARGE, "a size beyond a small integer: TOO_LARGE")
sv.script = Script(stat_ret=(0, 0))
check(z.load()[:2] == (z.EIO, EIO), "a short stat tuple: EIO")
sv.script = Script(stat_ret=None, size=-1)
check(z.load()[0] == z.EIO, "a negative size: EIO")
sv.script = Script(stat_ret=[0] * 10)
check(z.load()[0] == z.EIO, "a stat list instead of a tuple: EIO")
sv.script = Script(stat_exc=OSError(ENOENT))
check(z.load()[:2] == (z.MISSING, ENOENT), "stat raising ENOENT: MISSING")
sv.script = Script(stat_exc=OSError(EIO))
check(z.load()[:2] == (z.EIO, EIO), "stat raising EIO: EIO")
sv.script = Script(stat_exc=TypeError("broken"))
check(z.load()[:2] == (z.EIO, EIO), "stat raising another exception: EIO")
sv.script = Script(stat_exc=OSError("text"))
check(z.load()[:2] == (z.EIO, 0), "an OSError without a number: EIO, errno 0")
sv.script = Script(open_exc=MemoryError())
check(z.load()[:2] == (z.ENOMEM, 12), "open raising MemoryError: ENOMEM")
sv.script = Script(open_exc=OSError(ENOENT))
check(z.load()[:2] == (z.MISSING, ENOENT), "removed between stat and open: MISSING")

f0 = len(sv.files)
sv.script = Script(read_ret=lambda n: None)
check(z.load()[:2] == (z.EIO, EIO), "readinto returning None: EIO")
sv.script = Script(read_ret=lambda n: n + 1)
check(z.load()[:2] == (z.EIO, EIO), "readinto returning more than asked: EIO")
sv.script = Script(read_ret=lambda n: -1)
check(z.load()[:2] == (z.EIO, EIO), "readinto returning a negative count: EIO")
sv.script = Script(read_exc=OSError(EIO), close_exc=OSError(28))
check(z.load()[:2] == (z.EIO, EIO), "read and close fail: the read error stands")
sv.script = Script(close_exc=OSError(28))
check(z.load()[:2] == (z.EIO, 28) and wiped(), "only the close fails: EIO with its errno, nothing kept")
sv.script = Script(on_read=z.detach)
check(z.load()[0] == z.ESTALE and wiped(), "detached during the read: ESTALE")
z.attach(sv)
sv.script = Script(on_read=lambda: (z.detach(), z.attach(sv)))
check(z.load()[0] == z.ESTALE and wiped() and z.current() == z.MISSING, "reattached during the read: ESTALE")
z.attach(sv)
sv2 = ScriptVfs()
sv2.data["/ca.der"] = good


def swap_mount():
    vfs.umount(ROOT)
    vfs.mount(sv2, ROOT)


sv.script = Script(on_read=swap_mount)
check(z.load()[0] == z.ENODEV and wiped(), "another VFS mounted at /system during the read: ENODEV")
vfs.umount(ROOT)
vfs.mount(sv, ROOT)
check(closes(sv)[f0:] == [1] * 8, "every opened file was closed exactly once")
check(z.attach(sv) == 0, "reattach the scripted VFS")
sv.script = Script()
sv.data["/ca.der"] = PEM
check(z.load()[2] == z.PEM, "a PEM anchor on the scripted VFS")
z.detach()
unmount_all()

finish()

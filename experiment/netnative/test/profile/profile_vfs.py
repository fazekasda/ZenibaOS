# SPDX-License-Identifier: Apache-2.0
"""N18 fixture: the profile storage adapter firmware/net/profile_vfs.c.

  micropython profile_vfs.py patched|control

Runs on the netprofile unix port (patched: with the S06 FAT patch) or the
netprofileControl port (control: the same port without it). The patched run
checks every case and must end with "profile_vfs: ok". The control run only
repeats the deferred finaliser case and must end with
"profile_vfs control: hazard shown": without the patch the late close of a
writer whose close failed writes stale sectors over a host's edit, so the
patched result is the patch's work and not luck of the collector.

Synthetic contents only, never a network name or key.
"""
import gc
import os
import sys
import vfs

import _zpvtest as z

MODE = sys.argv[1] if len(sys.argv) > 1 else "patched"
ROOT = "/system"
ENOENT, EIO, ENOSPC = 2, 5, 28

_failed = []
_count = 0


def check(cond, name):
    global _count
    _count += 1
    if not cond:
        _failed.append(name)
    print("%s %s" % ("ok  " if cond else "FAIL", name))


def finish(line):
    if _failed or not _count:
        print("profile_vfs: FAILED %d of %d checks" % (len(_failed), _count))
        sys.exit(1)
    print(line)


def unmount_all():
    for path in (ROOT, "/host", "/other"):
        try:
            vfs.umount(path)
        except OSError:
            pass


def fresh_fat():
    """Formats the RAM device and mounts a new FAT at ROOT."""
    unmount_all()
    z.erase()
    vfs.VfsFat.mkfs(z.dev())
    fs = vfs.VfsFat(z.dev())
    vfs.mount(fs, ROOT)
    return fs


def host_read(name):
    try:
        with open(ROOT + "/" + name, "rb") as f:
            return f.read()
    except OSError:
        return None


# ---- a VFS with scripted files, for short I/O and failures -------------------


class Script:
    """What the scripted VFS does. Each field is a value or a callable."""

    def __init__(self, **kw):
        self.chunk = None        # bytes per readinto call, None for all
        self.read_ret = None     # replaces the readinto count if set
        self.read_exc = None
        self.write_ret = None    # replaces the write count if set
        self.write_exc = None
        self.flush_exc = None
        self.close_exc = None
        self.open_exc = None
        self.rename_exc = None
        for k, v in kw.items():
            setattr(self, k, v)


class ScriptFile:
    def __init__(self, fs, name, mode):
        self.fs, self.name, self.mode = fs, name, mode
        self.pos = 0
        self.closes = 0
        fs.files.append(self)
        if "w" in mode:
            fs.data[name] = b""

    def readinto(self, buf):
        s = self.fs.script
        if s.read_exc:
            raise s.read_exc
        data = self.fs.data[self.name]
        n = min(len(buf), len(data) - self.pos)
        if s.chunk is not None:
            n = min(n, s.chunk)
        buf[:n] = data[self.pos:self.pos + n]
        self.pos += n
        return n if s.read_ret is None else s.read_ret(len(buf))

    def write(self, b):
        s = self.fs.script
        if s.write_exc:
            raise s.write_exc
        self.fs.data[self.name] += bytes(b)
        return len(b) if s.write_ret is None else s.write_ret(len(b))

    def flush(self):
        if self.fs.script.flush_exc:
            raise self.fs.script.flush_exc

    def close(self):
        self.closes += 1
        if self.fs.script.close_exc:
            raise self.fs.script.close_exc


class ScriptVfs:
    def __init__(self):
        self.data = {}
        self.files = []
        self.script = Script()

    def mount(self, readonly, mkfs):
        pass

    def umount(self):
        pass

    def open(self, name, mode):
        if not name.startswith("/"):
            # The adapter must name files from the volume's root.
            raise OSError(EIO)
        if self.script.open_exc:
            raise self.script.open_exc
        if "r" in mode and name not in self.data:
            raise OSError(ENOENT)
        return ScriptFile(self, name, mode)

    def rename(self, a, b):
        if not (a.startswith("/") and b.startswith("/")):
            raise OSError(EIO)
        if self.script.rename_exc:
            raise self.script.rename_exc
        if a not in self.data:
            raise OSError(ENOENT)
        self.data[b] = self.data.pop(a)


def closes(fs):
    return [f.closes for f in fs.files]


# ---- the deferred finaliser ---------------------------------------------------


def drop_and_collect():
    """Collects after zeroing the C stack below this frame. A conservative
    collection scans whole frames, so a stale pointer to the dropped file
    in a finished frame could keep it alive and hide its finaliser. The
    caller made the failed call in a deeper frame that has returned."""
    z.scrub()
    for _ in range(4):
        gc.collect()


def failed_save():
    """Saves once, then once more while the flash service refuses writes
    after the first two. On this FAT the open writes nothing and the write,
    which allocates a cluster, writes two sectors, so the open and the write
    succeed, the flush fails and the single close fails too. Runs in its own
    frame so that drop_and_collect() can clear what the call left."""
    check(z.begin() == z.OK, "finaliser: begin")
    check(z.write(z.FILE, b"record-one") == (z.OK, 0), "finaliser: first save")
    writes = z.counts()[0]
    z.fail_after(2)
    check(z.write(z.TMP, b"record-two" * 8) == (z.EIO, EIO), "finaliser: the refused save fails with EIO")
    w, refused = z.counts()
    check(w == writes + 2, "finaliser: the open and the write succeeded (%d writes)" % (w - writes))
    check(refused == 2, "finaliser: the flush and the close were refused (%d refused)" % refused)
    z.end()


def deferred_finaliser():
    """A failed save's writer, dropped by the adapter, must do no I/O when
    its finaliser runs after a release, a host edit and a remount."""
    fs = fresh_fat()
    check(z.attach(fs) == z.OK, "finaliser: attach")
    failed_save()
    # Release for USB disk mode: detach, then unmount.
    z.detach()
    vfs.umount(ROOT)
    fs = None
    # The host edits the volume through its own mount.
    z.fail_after(-1)
    host = vfs.VfsFat(z.dev())
    vfs.mount(host, "/host")
    with open("/host/edit.txt", "wb") as f:
        f.write(b"host edit " * 40)
    vfs.umount("/host")
    host = None
    edited = z.image()
    writes = z.counts()[0]
    # The firmware mounts the volume again.
    fs = vfs.VfsFat(z.dev())
    vfs.mount(fs, ROOT)
    check(z.attach(fs) == z.OK, "finaliser: attach after remount")
    drop_and_collect()
    return z.image() == edited and z.counts()[0] == writes


if MODE == "control":
    print("control: unpatched FAT, deferred finaliser only")
    stale = not deferred_finaliser()
    check(stale, "control: the late close wrote over the host's edit")
    finish("profile_vfs control: hazard shown")
    sys.exit(0)

check(sys.implementation._build == "zeniba-netprofile", "runs on the netprofile port")

# ---- no volume ----------------------------------------------------------------

unmount_all()
z.erase()
check(z.attached() is False, "nothing attached at start")
check(z.begin() == z.ENODEV, "begin without a volume: ENODEV")
check(z.unbegun() == (z.EINVAL, z.EINVAL, z.EINVAL), "calls without begin: EINVAL")
check(z.attach(object()) == z.EINVAL, "attach an object without open and rename: EINVAL")

vfs.VfsFat.mkfs(z.dev())
fs = vfs.VfsFat(z.dev())
check(z.attach(fs) == z.EINVAL, "attach a FAT that is not mounted: EINVAL")
vfs.mount(fs, "/other")
check(z.attach(fs) == z.EINVAL, "attach a FAT mounted elsewhere: EINVAL")
vfs.umount("/other")

# ---- reading and writing on FAT -----------------------------------------------

fs = fresh_fat()
g0 = z.generation()
check(z.attach(fs) == z.OK, "attach the mounted public FAT")
g1 = z.generation()
check(g1 != g0 and z.attached(), "attach advances the generation")
check(z.begin() == z.OK, "begin")
check(z.begin() == z.EINVAL, "begin on an open transaction: EINVAL")
check(z.begin_other() == z.EBUSY, "a second transaction: EBUSY")

check(z.read(z.FILE, 2049) == (z.ENOENT, ENOENT, b""), "read an absent wifi.json: ENOENT")
check(z.rename(z.TMP, z.FILE) == (z.ENOENT, ENOENT), "rename an absent wifi.new: ENOENT")
rec = b'{"v": 1, "selected": null, "networks": []}'
check(z.write(z.TMP, rec) == (z.OK, 0), "write wifi.new")
check(host_read("wifi.new") == rec, "wifi.new holds the bytes")
check(z.read(z.TMP, 2049) == (z.OK, 0, rec), "read wifi.new back")
check(z.rename(z.TMP, z.FILE) == (z.OK, 0), "rename wifi.new to wifi.json")
check(host_read("wifi.json") == rec and host_read("wifi.new") is None, "the rename moved the file")
check(z.read(z.TMP, 2049)[0] == z.ENOENT, "wifi.new is gone")

rec2 = b'{"v":1,"selected":null,"networks":[]}'
check(z.write(z.TMP, rec2) == (z.OK, 0), "write a second record")
check(z.rename(z.TMP, z.FILE) == (z.OK, 0), "rename over an existing wifi.json")
check(host_read("wifi.json") == rec2, "the rename replaced wifi.json")
check(z.write(z.FILE, b"x" * 50) == (z.OK, 0) and z.write(z.FILE, b"short") == (z.OK, 0),
      "write truncates")
check(host_read("wifi.json") == b"short", "a rewrite leaves no old tail")
check(z.write(z.TMP, b"") == (z.OK, 0) and z.read(z.TMP, 10) == (z.OK, 0, b""), "an empty file")

# The 2,048 byte limit: the caller reads 2,049 bytes to see an oversized file.
for size in (2047, 2048, 2049, 2050, 4000):
    body = bytes((i * 7 + size) & 0xFF for i in range(size))
    z.write(z.FILE, body)
    r = z.read(z.FILE, 2049)
    check(r == (z.OK, 0, body[:2049]), "a %d byte file reads as %d bytes" % (size, min(size, 2049)))
check(z.read(z.FILE, 0) == (z.OK, 0, b""), "a read of 0 bytes")
check(z.read(z.FILE, 1)[2] == bytes([4000 & 0xFF]), "a read of 1 byte")

check(z.rename(z.FILE, z.FILE)[0] == z.EINVAL, "rename onto itself: EINVAL")
check(z.read(2, 10)[0] == z.EINVAL and z.write(-1, b"a")[0] == z.EINVAL, "an unknown name: EINVAL")
check(z.rename(z.TMP, 7)[0] == z.EINVAL, "rename to an unknown name: EINVAL")
z.end()
check(z.read(z.FILE, 10)[0] == z.EINVAL, "read after end: EINVAL")
z.end()
check(z.begin() == z.OK, "end is idempotent and frees the slot")

# ---- the volume's current directory -------------------------------------------

# os.chdir() into a subdirectory sets the FAT's own current directory, and
# os.chdir() elsewhere leaves it there. The adapter must still use the root.
os.mkdir(ROOT + "/sub")
for name in ("wifi.json", "wifi.new"):
    with open(ROOT + "/sub/" + name, "wb") as f:
        f.write(b"sub " + name.encode())
with open(ROOT + "/wifi.json", "wb") as f:
    f.write(b"root record")
try:
    os.remove(ROOT + "/wifi.new")
except OSError:
    pass
os.chdir(ROOT + "/sub")
os.chdir("/")
check(z.read(z.FILE, 2049) == (z.OK, 0, b"root record"), "after chdir: read takes the root wifi.json")
check(z.read(z.TMP, 2049)[0] == z.ENOENT, "after chdir: the root wifi.new is absent")
check(z.write(z.TMP, b"root next") == (z.OK, 0), "after chdir: write wifi.new")
check(host_read("wifi.new") == b"root next", "after chdir: the write went to the root")
check(z.rename(z.TMP, z.FILE) == (z.OK, 0), "after chdir: rename")
check(host_read("wifi.json") == b"root next" and host_read("wifi.new") is None,
      "after chdir: the rename replaced the root wifi.json")
check(host_read("sub/wifi.json") == b"sub wifi.json" and host_read("sub/wifi.new") == b"sub wifi.new",
      "after chdir: the files in the subdirectory are untouched")
os.chdir(ROOT + "/sub")
check(z.read(z.FILE, 2049) == (z.OK, 0, b"root next"), "inside the subdirectory: read takes the root file")
os.chdir("/")

# ---- ownership -----------------------------------------------------------------

check(z.read(z.FILE, 10)[0] == z.OK, "the owned volume reads")
vfs.umount(ROOT)
check(z.read(z.FILE, 10)[0] == z.ENODEV, "unmounted without detach: ENODEV")
check(z.write(z.TMP, b"a")[0] == z.ENODEV and z.rename(z.TMP, z.FILE)[0] == z.ENODEV,
      "write and rename refused while unmounted")
other = vfs.VfsFat(z.dev())
vfs.mount(other, ROOT)
check(z.read(z.FILE, 10)[0] == z.ENODEV, "another FAT object at /system: ENODEV")
vfs.umount(ROOT)
ph = ScriptVfs()
ph.data["/wifi.json"] = b"placeholder"
vfs.mount(ph, ROOT)
check(z.read(z.FILE, 20)[0] == z.ENODEV, "a placeholder at /system: ENODEV")
vfs.umount(ROOT)
vfs.mount(fs, "/other")
check(z.read(z.FILE, 10)[0] == z.ENODEV, "the owned FAT at another path: ENODEV")
vfs.umount("/other")
vfs.mount(fs, ROOT)
check(z.read(z.FILE, 10)[0] == z.OK, "the owned object back at /system reads again")
z.end()
vfs.umount(ROOT)
check(z.begin() == z.ENODEV, "begin while the owned FAT is unmounted: ENODEV")
vfs.mount(fs, ROOT)

# ---- detach and stale generations ----------------------------------------------

check(z.begin() == z.OK, "begin under generation g1")
z.detach()
check(not z.attached() and z.generation() != g1, "detach advances the generation")
check(z.read(z.FILE, 10)[0] == z.ESTALE, "read after detach: ESTALE")
with open(ROOT + "/wifi.new", "wb") as f:
    f.write(b"keep")
check(z.write(z.TMP, b"a")[0] == z.ESTALE, "write after detach: ESTALE")
check(host_read("wifi.new") == b"keep", "a stale write touched nothing")
check(z.begin_other() == z.EBUSY, "the stale transaction still holds the slot")
check(z.attach(fs) == z.OK, "reattach the same object")
check(z.rename(z.TMP, z.FILE)[0] == z.ESTALE, "the same object reattached: still ESTALE")
z.end()
check(z.begin() == z.OK and z.read(z.FILE, 1)[0] == z.OK, "a new transaction reads")
g2 = z.generation()
check(z.attach(fs) == z.OK and z.generation() != g2, "attach while attached advances the generation")
check(z.read(z.FILE, 1)[0] == z.ESTALE, "the open transaction is stale after a second attach")
z.end()
z.detach()
check(z.begin() == z.ENODEV, "begin after detach: ENODEV")
# The adapter keeps the object alive only while attached.
vfs.umount(ROOT)

# ---- short I/O and failures on a scripted VFS ----------------------------------

sv = ScriptVfs()
vfs.mount(sv, ROOT)
check(z.attach(sv) == z.OK, "attach a scripted VFS")
check(z.begin() == z.OK, "begin on the scripted VFS")
body = bytes(range(256)) * 8 + b"!"  # 2,049 bytes

sv.data["/wifi.json"] = body
sv.script = Script(chunk=1)
check(z.read(z.FILE, 2049) == (z.OK, 0, body), "short reads of one byte are repeated")
sv.script = Script(chunk=100)
check(z.read(z.FILE, 2049) == (z.OK, 0, body), "short reads of 100 bytes are repeated")
check(closes(sv)[-2:] == [1, 1], "each read closes its file once")
sv.script = Script(read_ret=lambda n: None)
check(z.read(z.FILE, 10)[:2] == (z.EIO, EIO), "readinto returning None: EIO")
sv.script = Script(read_ret=lambda n: n + 1)
check(z.read(z.FILE, 10)[:2] == (z.EIO, EIO), "readinto returning more than asked: EIO")
sv.script = Script(read_ret=lambda n: -1)
check(z.read(z.FILE, 10)[:2] == (z.EIO, EIO), "readinto returning a negative count: EIO")
sv.script = Script(read_exc=OSError(EIO))
check(z.read(z.FILE, 10)[:2] == (z.EIO, EIO), "readinto raising OSError: EIO")
sv.script = Script(read_exc=MemoryError())
check(z.read(z.FILE, 10)[0] == z.ENOMEM, "readinto raising MemoryError: ENOMEM")
sv.script = Script(read_exc=OSError(EIO), close_exc=OSError(ENOSPC))
check(z.read(z.FILE, 10)[:2] == (z.EIO, EIO), "a failed close after a failed read keeps the first error")
check(closes(sv)[-6:] == [1] * 6, "every failed read closed its file once")
sv.script = Script(close_exc=OSError(EIO))
check(z.read(z.FILE, 10)[:3] == (z.EIO, EIO, b""), "a read whose close fails: EIO and no data")
sv.script = Script(open_exc=OSError(ENOENT))
check(z.read(z.FILE, 10)[:2] == (z.ENOENT, ENOENT), "open raising ENOENT: ENOENT")
sv.script = Script(open_exc=TypeError("broken"))
check(z.read(z.FILE, 10)[:2] == (z.EIO, EIO), "open raising another exception: EIO")
sv.script = Script(open_exc=OSError("text"))
check(z.read(z.FILE, 10)[:2] == (z.EIO, 0), "an OSError without a number: EIO, errno 0")

n = len(sv.files)
sv.script = Script(write_ret=lambda n: n - 1)
check(z.write(z.TMP, b"abcdef") == (z.EIO, EIO), "a short write: EIO")
sv.script = Script(write_ret=lambda n: None)
check(z.write(z.TMP, b"abcdef") == (z.EIO, EIO), "write returning None: EIO")
sv.script = Script(write_ret=lambda n: n + 1)
check(z.write(z.TMP, b"abcdef") == (z.EIO, EIO), "write returning more than asked: EIO")
sv.script = Script(write_exc=OSError(ENOSPC))
check(z.write(z.TMP, b"abcdef") == (z.EIO, ENOSPC), "write raising ENOSPC: EIO with errno 28")
sv.script = Script(flush_exc=OSError(EIO), close_exc=OSError(ENOSPC))
check(z.write(z.TMP, b"abcdef") == (z.EIO, EIO), "flush and close fail: the flush error stands")
sv.script = Script(close_exc=OSError(ENOSPC))
check(z.write(z.TMP, b"abcdef") == (z.EIO, ENOSPC), "only close fails: EIO with its errno")
check(closes(sv)[n:] == [1] * 6, "every write closed its file exactly once")
drop_and_collect()
check(closes(sv)[n:] == [1] * 6, "no close is repeated after a collection")
sv.script = Script()
check(z.write(z.TMP, b"abcdef") == (z.OK, 0) and sv.data["/wifi.new"] == b"abcdef", "a whole write")
sv.script = Script(rename_exc=OSError(EIO))
check(z.rename(z.TMP, z.FILE) == (z.EIO, EIO), "rename raising: EIO")
sv.script = Script()
check(z.rename(z.TMP, z.FILE) == (z.OK, 0) and sv.data["/wifi.json"] == b"abcdef", "rename on the scripted VFS")
z.end()
z.detach()
vfs.umount(ROOT)

# ---- a failed close on FAT and the deferred finaliser --------------------------

check(deferred_finaliser(), "finaliser: the dropped writer did no I/O after the remount")
z.begin()
check(z.read(z.FILE, 2049) == (z.OK, 0, b"record-one"), "finaliser: the remounted volume keeps the old record")
check(host_read("edit.txt") == b"host edit " * 40, "finaliser: the host's file is intact")
z.end()
z.detach()
unmount_all()

finish("profile_vfs: ok")

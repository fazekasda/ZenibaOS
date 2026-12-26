# SPDX-License-Identifier: Apache-2.0
#
# The lock around FatFs and littlefs with two threads, which run at once: the
# unix port has no global lock. The block device below them is Python and looks
# at the lock from inside every call.
import gc
import os
import sys
import time
import vfs

import _fsgtest as g
import _k16test as k
import _thread
import micropython

# The collector of the unix port stops the other thread by a signal.
gc.disable()
WAIT_MS = 10000
# For a mutant: what not to look at, so that a later case has to find it.
SKIP = sys.argv[1:]


def case(name):
    global current
    current = name
    print("run " + name)


def check(ok, what=""):
    if not ok:
        print("FAIL " + current + " " + what)
        sys.exit(1)


def passed():
    check(g.free(), "the lock is still held")
    check(g.sched() == 0, "the scheduler is still locked")
    print("case " + current + ": ok")


class Disk:
    def __init__(self, blocks):
        self.data = bytearray(512 * blocks)
        self.blocks = blocks
        self.inside = [0, 0]
        self.calls = 0
        self.unlocked = self.overlap = False
        self.hook = None

    def _use(self, op):
        me = g.core()
        self.calls += 1
        self.inside[me] += 1
        if self.inside[1 - me]:
            self.overlap = True
        # Core 0 holds the scheduler as well. Core 1 leaves it alone.
        if (g.free() and "lock" not in SKIP) or (me == 0 and g.sched() == 0 and "sched" not in SKIP):
            self.unlocked = True
        hook = self.hook
        if hook:
            hook(op)
        self.inside[me] -= 1

    def readblocks(self, n, buf, off=0):
        self._use("read")
        at = n * 512 + off
        buf[:] = memoryview(self.data)[at : at + len(buf)]

    def writeblocks(self, n, buf, off=0):
        self._use("write")
        at = n * 512 + off
        self.data[at : at + len(buf)] = buf

    def ioctl(self, op, arg):
        # The size of a new volume, which no other core knows yet.
        if op == 4:
            return self.blocks
        if op == 5:
            return 512
        if op != 1:
            self._use("ioctl")
        return 0


def volume(cls, path):
    disk = Disk(512)
    if cls is vfs.VfsFat:
        cls.mkfs(disk)
    else:
        cls.mkfs(disk, progsize=256, readsize=256, lookahead=32)
    vfs.mount(cls(disk), path)
    return disk


A = bytes(range(256)) * 12
B = bytes(255 - i for i in range(256)) * 12


def write(path, data):
    with open(path, "wb") as f:
        f.write(data)


def read(path):
    with open(path, "rb") as f:
        return f.read()


def wait(what):
    end = time.ticks_add(time.ticks_ms(), WAIT_MS)
    while not what():
        if time.ticks_diff(end, time.ticks_ms()) < 0:
            return False
        time.sleep_ms(1)
    return True


case("setup")
fat = volume(vfs.VfsFat, "/fat")
lfs = volume(vfs.VfsLfs2, "/lfs")
DISKS = (("/fat", fat), ("/lfs", lfs))
for path, disk in DISKS:
    write(path + "/a long name.bin", A)
    write(path + "/another long name.bin", B)

# No memory for the path: nothing is left that closes a file that never opened.
# First, while the heap is in one piece.
if "memory" not in SKIP:
    case("memory")
    os.chdir("/lfs")
    gc.collect()
    # Room for this name and for the copy in vfs.c, not for the path.
    name = "n" * (gc.mem_free() * 2 // 5)
    try:
        open(name)
        got = None
    except MemoryError:
        got = True
    check(got, "the path had room")
    del name
    for i in range(3):
        gc.collect()
    os.chdir("/")
    check(read("/lfs/a long name.bin") == A)
    passed()

# Every call of the two filesystems that uses the block device holds the lock.
case("held")
for path, disk in DISKS:
    os.mkdir(path + "/dir")
    write(path + "/dir/x", A)
    with open(path + "/dir/x", "r+b") as f:
        check(f.seek(700) == 700 and f.tell() == 700)
        f.write(b"abc")
        f.flush()
        f.seek(0, 2)
        f.write(b"end")
    check(read(path + "/dir/x") == A[:700] + b"abc" + A[703:] + b"end")
    os.rename(path + "/dir/x", path + "/dir/y")
    check([e[0] for e in os.ilistdir(path + "/dir")] == ["y"])
    check(os.stat(path + "/dir/y")[6] == len(A) + 3)
    os.statvfs(path)
    os.chdir(path + "/dir")
    check(os.getcwd() == path + "/dir")
    os.chdir(path)
    os.chdir("/")
    os.remove(path + "/dir/y")
    os.rmdir(path + "/dir")
    os.sync()
    check(disk.calls > 20 and not disk.unlocked, path)
passed()

# While core 1 is in a call, core 0 does not get to the block device.
for path, disk in DISKS:
    case("exclusive_" + path[1:])
    state = {"in": False, "a": None, "timed": False}

    def hook(op):
        if g.core() == 1 and not state["in"]:
            state["in"] = True
            # Until core 0 is here as well or waits for the lock.
            wait(lambda: disk.inside[0] or g.span())
            state["timed"] = g.span() == 1

    def core1():
        try:
            state["a"] = read(path + "/a long name.bin")
        except Exception as e:
            state["a"] = repr(e)

    disk.hook = hook
    _thread.start_new_thread(core1, ())
    check(wait(lambda: state["in"]), "core 1 did not start")
    b = read(path + "/another long name.bin")
    check(wait(lambda: state["a"] is not None), "core 1 did not end")
    disk.hook = None
    check(not disk.overlap, "both cores in one volume")
    check(state["a"] == A and b == B, "wrong bytes")
    check(state["timed"] and g.span() == 0, "the wait of core 0 is not timed")
    passed()

# A block device that uses the other volume in the middle of a call.
case("nested")
seen = []
fat.hook = lambda op: seen or seen.append(os.stat("/lfs/a long name.bin")[6])
check(read("/fat/a long name.bin") == A and seen == [len(A)])
fat.hook = None
passed()

# An exception from the block device ends the call and the lock.
case("exception")


def fails(op):
    raise ValueError(op)


for path, disk in DISKS:
    disk.hook = fails
    try:
        os.stat(path + "/no such file")
        got = None
    except ValueError as e:
        got = e.args[0]
    disk.hook = None
    disk.inside[0] = 0
    check(got == "read", path)
    check(g.free(), "the lock is still held")
    check(g.sched() == 0, "the scheduler is still locked")
    check(read(path + "/a long name.bin") == A, path)
passed()

# A held HOME ends a block device that never returns.
case("interrupt")


def loops(op):
    k.interrupt()
    while True:
        pass


for path, disk in DISKS:
    disk.hook = loops
    try:
        os.stat(path + "/no such file")
        got = False
    except KeyboardInterrupt:
        got = True
    disk.hook = None
    disk.inside[0] = 0
    check(got and g.free() and g.sched() == 0, path)
    check(read(path + "/a long name.bin") == A, path)
passed()

# A callback that comes due in the middle of a call runs after it.
case("callback_waits")
log = []
due = "callback" not in SKIP


def callback(_):
    log.append(fat.inside[0])
    log.append(os.stat("/fat/a long name.bin")[6])


def schedules(op):
    if due and not log:
        log.append("due")
        micropython.schedule(callback, 0)
        for i in range(100):
            pass
        log.append("read")


fat.hook = schedules
check(read("/fat/another long name.bin") == B)
fat.hook = None
check(not due or log == ["due", "read", 0, len(A)], str(log))
passed()

# So does a VM abort (K16).
case("abort_waits")
log = []


def aborts(op):
    if not log:
        k.abort()
        for i in range(100):
            pass
        log.append("read")


def body():
    fat.hook = aborts
    # Not os.stat(): FatFs may still have that sector.
    read("/fat/a long name.bin")
    while True:
        pass


check(k.guarded(body) and log == ["read"], str(log))
fat.hook = None
check(fat.inside[0] == 0 and read("/fat/a long name.bin") == A)
passed()

# Core 1 runs no scheduled work and does not lock the scheduler for core 0.
case("core1_scheduler")
log = []


def core1():
    fat.hook = lambda op: log.append(g.sched())
    read("/fat/a long name.bin")
    fat.hook = None
    log.append("end")


_thread.start_new_thread(core1, ())
check(wait(lambda: log and log[-1] == "end"))
check(len(log) > 1 and set(log[:-1]) == {0}, str(log))
passed()

# A relative path on littlefs belongs to the core that made it. Core 0 waits for the
# lock with its path, and core 1 makes another path in the same volume meanwhile.
W = "/lfs/w"


def against(other, op):
    state = {"in": False, "met": False, "end": None}

    def hook(_):
        if g.core() == 1 and not state["in"]:
            state["in"] = True
            state["met"] = wait(lambda: g.span())
            other()

    def core1():
        try:
            read("/fat/a long name.bin")
            state["end"] = ""
        except Exception as e:
            state["end"] = repr(e)

    fat.hook = hook
    _thread.start_new_thread(core1, ())
    check(wait(lambda: state["in"]), "core 1 did not start")
    try:
        got = op()
    except OSError as e:
        got = e
    check(wait(lambda: state["end"] is not None), "core 1 did not end")
    fat.hook = None
    check(state["end"] == "", str(state["end"]))
    check(state["met"], "core 0 did not wait with its path")
    return got


def names(path=W):
    return sorted(e[0] for e in os.ilistdir(path))


os.mkdir(W)
os.chdir(W)
if "paths" not in SKIP:
    case("paths")
    for name, data in (("one", A), ("two", B[:99])):
        write(name, data)
        os.mkdir("d_" + name)
        write("d_" + name + "/in_" + name, b"")
    os.mkdir("mod_two")
    write("mod_one.py", b"x = 1")
    start = names()

    def two(name):
        return lambda: os.stat(name)

    check(against(two("two"), lambda: read("one")) == A, "open")
    check(against(two("two"), lambda: os.stat("one")[6]) == len(A), "stat")
    check(against(two("d_two"), lambda: names("d_one")) == ["in_one"], "ilistdir")
    path = sys.path[:]
    sys.path[:] = [""]
    check(getattr(against(two("mod_two"), lambda: __import__("mod_one")), "x", 0) == 1, "import")
    sys.path[:] = path
    # Another path that exists, or the other core's stat() would end in an error.
    for op, one, two_ in ((os.remove, "f_one", "f_two"), (os.rmdir, "e_one", "e_two")):
        for name in (one, two_):
            write(name, b"") if op is os.remove else os.mkdir(name)
        against(two(two_), lambda: op(one))
        check(names() == sorted(start + [two_]), str(op))
        op(two_)
    against(two("mod_two"), lambda: os.mkdir("new_one"))
    check(names() == sorted(start + ["new_one"]), "mkdir")
    against(two("d_two"), lambda: os.rename("new_one", "moved"))
    check(names() == sorted(start + ["moved"]), "rename")
    os.rmdir("moved")
    against(two("d_two"), lambda: os.chdir("d_one"))
    check(os.getcwd() == W + "/d_one", "chdir")
    os.chdir("..")
    check(os.getcwd() == W, "chdir")
    # The other core changes the current directory under a path that is made.
    check(against(lambda: os.chdir("d_two"), lambda: names("")) == start, "ilistdir and chdir")
    check(os.getcwd() == W + "/d_two" and names("") == ["in_two"])
    os.chdir(W)
    passed()

# getcwd() gives one of the directories that the other core sets, never a mix.
if "cwd" not in SKIP:
    case("cwd")
    DIRS = [W + "/" + c * n for c, n in (("a", 3), ("b", 60), ("c", 200))]
    for path in DIRS:
        os.mkdir(path)
    os.chdir(DIRS[0])
    state = {"stop": False, "end": None}

    def core1():
        try:
            while not state["stop"]:
                for path in DIRS:
                    os.chdir(path)
            state["end"] = ""
        except Exception as e:
            state["end"] = repr(e)

    _thread.start_new_thread(core1, ())
    seen = set()
    for i in range(100000):
        seen.add(os.getcwd())
    state["stop"] = True
    check(wait(lambda: state["end"] is not None), "core 1 did not end")
    check(state["end"] == "", str(state["end"]))
    check(seen == set(DIRS), str(seen - set(DIRS))[:300])
    os.chdir("/")
    passed()
os.chdir("/")


# A plain name on the volume at "/", as on the badge, with no chdir().
case("plain_names")
root = volume(vfs.VfsLfs2, "/")
write("two.txt", b"2" * 500)
ended = []


def core1():
    try:
        for i in range(400):
            write("one.txt", b"1" * 3000)
        ended.append(None)
    except Exception as e:
        ended.append(repr(e))


_thread.start_new_thread(core1, ())
while not ended:
    try:
        got = read("two.txt")
    except OSError as e:
        got = e
    check(got == b"2" * 500, "the other core's file: " + str(got)[:20])
check(ended == [None], str(ended))
check(read("one.txt") == b"1" * 3000 and not root.overlap and not root.unlocked)
vfs.umount("/")
passed()


# A volume in Python, which looks at the current volume in the middle of getcwd().
class Volume:
    def mount(self, readonly, mkfs):
        pass

    def umount(self):
        pass

    def chdir(self, path):
        pass

    def getcwd(self):
        os.chdir("/")
        return "/x"


case("cwd_volume")
vfs.mount(Volume(), "/py")
os.chdir("/py/x")
check(os.getcwd() == "/py/x" and os.getcwd() == "/")
vfs.umount("/py")
passed()

# Both cores change the mount table.
case("mounts")
table = vfs.mount()
ended = []


def mounts(root):
    try:
        for i in range(20000):
            fs = Volume()
            vfs.mount(fs, root)
            vfs.umount(fs)
        ended.append(None)
    except Exception as e:
        ended.append(repr(e))


_thread.start_new_thread(mounts, ("/one",))
mounts("/zero")
check(wait(lambda: len(ended) == 2), "core 1 did not end")
check(ended == [None, None], str(ended))
check(vfs.mount() == table, "the table has changed")
passed()

# Both cores at work on both volumes.
case("both_work")
ended = []


def work(name, data):
    try:
        for i in range(30):
            for path, disk in DISKS:
                p = path + "/" + name + " file %d.bin" % (i % 3)
                write(p, data[i:])
                if read(p) != data[i:] or os.stat(p)[6] != len(data) - i:
                    raise ValueError("wrong bytes in " + p)
                if len(list(os.ilistdir(path))) < 3:
                    raise ValueError("wrong list of " + path)
        ended.append(None)
    except Exception as e:
        ended.append(repr(e))


_thread.start_new_thread(work, ("core one", A))
work("core zero", B)
check(wait(lambda: len(ended) == 2), "core 1 did not end")
check(ended == [None, None], str(ended))
check(not fat.overlap and not lfs.overlap and not fat.unlocked and not lfs.unlocked, "a call without the lock")
passed()
print("fs_guard: ok")

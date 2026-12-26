# SPDX-License-Identifier: Apache-2.0
#
# The lock around FatFs and littlefs with two threads, which run at once: the
# unix port has no global lock. The block device below them is Python and looks
# at the lock from inside every call.
#
# No result depends on the speed of the machine. Where the order of the two threads
# matters, one of them waits until the other is at a certain place. The cases in which
# both just work, cwd_race, both_work and collect, do a fixed amount of work, and no
# planted fault counts on them.
#
# Nothing protects an object that both threads change: a list can lose an entry, and a
# table can move while the other thread looks into it. So each thread stores its result
# in a place of its own that was there before the thread started, and core 0 defines no
# new global name while core 1 runs.
import gc
import os
import sys
import time
import vfs

import _fsgtest as g
import _k16test as k
import _thread
import micropython

# This port runs finalisers inside a collection, where one may wait for the lock of a
# thread that the collection stopped. The badge runs them later (docs/threaded-vm.md).
# So only the case "collect" collects by itself, and it leaves nothing open.
gc.disable()
# Only for something that never comes. No planted fault needs it.
WAIT_MS = 120000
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
        self.calls = [0, 0]
        self.unlocked = self.overlap = False
        self.hook = None

    def _use(self, op):
        me = g.core()
        self.calls[me] += 1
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


def wait(what, limit=True):
    end = time.ticks_add(time.ticks_ms(), WAIT_MS)
    while not what():
        if limit and time.ticks_diff(end, time.ticks_ms()) < 0:
            return False
        time.sleep_ms(1)
    return True


def tried(op):
    try:
        return op()
    except Exception as e:
        return repr(e)


def on_core1(op):
    """Does all of op on core 1 while core 0 stands still here."""
    end = ["pending"]

    def core1():
        try:
            op()
            end[0] = ""
        except Exception as e:
            end[0] = repr(e)

    _thread.start_new_thread(core1, ())
    check(wait(lambda: end[0] != "pending"), "core 1 did not end")
    check(end[0] == "", end[0])


case("setup")
check(g.recursive(), "the lock was not initialised")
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
    check(disk.calls[0] > 20 and not disk.unlocked, path)
passed()

# While core 1 is in a call, core 0 does not get to the block device.
for path, disk in DISKS:
    case("exclusive_" + path[1:])
    state = {"in": False, "a": None, "b": None, "timed": False}

    def hook(op):
        if g.core() == 1 and not state["in"]:
            state["in"] = True
            # Until core 0 waits for the lock, or has read its file without it.
            wait(lambda: g.waits() or state["b"] is not None)
            state["timed"] = g.span() == 1

    def core1():
        state["a"] = tried(lambda: read(path + "/a long name.bin"))

    disk.hook = hook
    _thread.start_new_thread(core1, ())
    check(wait(lambda: state["in"]), "core 1 did not start")
    state["b"] = tried(lambda: read(path + "/another long name.bin"))
    check(wait(lambda: state["a"] is not None), "core 1 did not end")
    disk.hook = None
    check(not disk.overlap, "both cores in one volume")
    check(state["a"] == A and state["b"] == B, "wrong bytes")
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


# Only core 1 uses the log until it has ended.
on_core1(core1)
check(log and set(log) == {0}, str(log))
passed()

# A relative path on littlefs belongs to the core that made it. Core 0 waits for the
# lock with its path, and core 1 makes another path in the same volume meanwhile.
W = "/lfs/w"


def against(other, op):
    state = {"in": False, "met": False, "done": False, "end": None}

    def hook(_):
        if g.core() == 1 and not state["in"]:
            state["in"] = True
            wait(lambda: g.waits() or state["done"])
            state["met"] = g.span() == 1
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
    except Exception as e:
        got = e
    state["done"] = True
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

# rename() takes the directory of both names at one moment. Core 1 changes the directory
# at each allocation of the call. A mix would move "x" to the other directory.
if "rename" not in SKIP:
    case("rename")
    for name in ("r_a", "r_b"):
        os.mkdir(W + "/" + name)
    write(W + "/r_a/x", A)
    n = 0
    hooked = True
    while hooked:
        n += 1
        os.chdir(W + "/r_a")
        g.at_malloc(n, lambda: on_core1(lambda: os.chdir(W + "/r_b")))
        try:
            os.rename("x", "x")
        except OSError as e:
            check(e.errno == 2, repr(e))
        hooked = g.hooked()
        check(names(W + "/r_a") == ["x"], "moved to the other directory")
    check(n > 2, "core 1 did not come in between the names")
    os.chdir(W)
    passed()

# With its interrupts disabled a core does not wait for the lock: the call raises
# EBUSY and has done nothing. A call that gets the lock at once works.
case("busy")
os.chdir("/")
MORE = bytes(range(256)) * 4
for path, disk in DISKS:
    write(path + "/mod_busy.py", b"x = 1")
    os.mkdir(path + "/empty")
state = {"in": False, "go": False, "failed": None, "end": None}


def hook(_):
    if g.core() == 1:
        state["in"] = True
        # Or until core 0 waits, which it must not do here.
        wait(lambda: state["go"] or g.waits())


def core1():
    try:
        state["end"] = read("/fat/a long name.bin") == A
    except Exception as e:
        state["end"] = repr(e)


files = [open(path + "/open.bin", "w+b") for path, disk in DISKS]
for f in files:
    f.write(MORE)
    f.seek(700)
lists = [os.ilistdir(path) for path, disk in DISKS]
start = [names(path) for path, disk in DISKS]
sys_path = sys.path[:]


def busy(what, op):
    g.irq(True)
    try:
        op()
        got = None
    except Exception as e:
        got = e
    g.irq(False)
    if not (isinstance(got, OSError) and got.errno == 16):
        raise ValueError(what + ": " + repr(got))
    if g.sched() or g.span():
        raise ValueError(what + ": the scheduler or the span")


def imports(path):
    sys.path[:] = [path]
    __import__("mod_busy")


def all_busy():
    for (path, disk), f, entries in zip(DISKS, files, lists):
        p = path + "/a long name.bin"
        for mode in ("rb", "wb", "ab", "r+b"):
            busy(path + " open " + mode, lambda: open(p, mode))
        busy(path + " read", lambda: f.read(10))
        busy(path + " read all", lambda: f.read())
        busy(path + " readinto", lambda: f.readinto(bytearray(4)))
        busy(path + " write", lambda: f.write(b"lost"))
        busy(path + " seek", lambda: f.seek(3))
        busy(path + " tell", lambda: f.tell()) if disk is lfs else None
        busy(path + " flush", lambda: f.flush())
        busy(path + " stat", lambda: os.stat(p))
        busy(path + " statvfs", lambda: os.statvfs(path))
        busy(path + " ilistdir", lambda: os.ilistdir(path))
        busy(path + " next", lambda: next(entries))
        busy(path + " mkdir", lambda: os.mkdir(path + "/new"))
        busy(path + " rmdir", lambda: os.rmdir(path + "/empty"))
        busy(path + " remove", lambda: os.remove(p))
        busy(path + " rename", lambda: os.rename(p, path + "/new"))
        busy(path + " chdir", lambda: os.chdir(path + "/empty"))
        busy(path + " import", lambda: imports(path))
    busy("sync", os.sync)
    busy("mkfs", lambda: vfs.VfsLfs2.mkfs(Disk(64)))
    busy("mount", lambda: vfs.VfsFat(Disk(64)))


fat.hook = hook
_thread.start_new_thread(core1, ())
check(wait(lambda: state["in"]), "core 1 did not start")
state["failed"] = tried(all_busy)
# Core 1 ends first, whatever has happened here.
state["go"] = True
check(wait(lambda: state["end"] is not None), "core 1 did not end")
fat.hook = None
check(state["failed"] is None, str(state["failed"]))
check(state["end"] is True, str(state["end"]))
sys.path[:] = sys_path
# The file and listing objects that a busy open left behind have nothing to close.
for i in range(3):
    gc.collect()
for (path, disk), f, entries, had in zip(DISKS, files, lists, start):
    # With interrupts disabled, and nobody has the lock.
    g.irq(True)
    check(f.tell() == 700 and f.read() == MORE[700:], path + " position")
    f.close()
    check(read(path + "/a long name.bin") == A and names(path) == had, path)
    check(sorted(e[0] for e in entries) == had, path + " listing")
    g.irq(False)


# These wait. Core 1 leaves the lock when it sees core 0 wait.
def waits(op):
    def off():
        g.irq(True)
        try:
            return op()
        finally:
            g.irq(False)

    against(lambda: None, off)


for path, disk in DISKS:
    f = open(path + "/open.bin", "wb")
    f.write(B)
    waits(f.close)
    check(read(path + "/open.bin") == B, path + " close")
    os.remove(path + "/open.bin")
    os.rmdir(path + "/empty")
disk = volume(vfs.VfsLfs2, "/more")
waits(lambda: vfs.umount("/more"))
waits(lambda: vfs.mount(disk, "/more"))
check(any(at == "/more" and isinstance(fs, vfs.VfsLfs2) for fs, at in vfs.mount()), "mount")
vfs.umount("/more")
passed()

# getcwd() gives the old directory or the new one, never a mix, when the other core
# changes it at any allocation of the call. The same in the middle of a chdir().
if "cwd" not in SKIP:
    case("cwd")
    DIRS = [W + "/" + c * n for c, n in (("a", 3), ("b", 60), ("c", 200))]
    for path in DIRS:
        os.mkdir(path)
    seen = []

    def getcwd():
        try:
            seen.append(os.getcwd())
        except Exception as e:
            seen.append(repr(e))

    for op in ("getcwd", "chdir"):
        for old in DIRS:
            for new in DIRS:
                n = 0
                hooked = old != new
                while hooked:
                    n += 1
                    os.chdir(old)
                    seen.clear()
                    if op == "getcwd":
                        g.at_malloc(n, lambda: on_core1(lambda: os.chdir(new)))
                        getcwd()
                    else:
                        g.at_malloc(n, lambda: on_core1(getcwd))
                        os.chdir(new)
                    hooked = g.hooked()
                    getcwd()
                    check(set(seen) <= {old, new}, op + ": " + str(seen)[:300])
                    check(seen[-1] == (new if hooked or op == "chdir" else old), op + " after it")
                check(old == new or n > 1, "core 1 did not come in between")
    os.chdir("/")
    passed()

    # Both at once, for what goes wrong between two instructions and not at an allocation.
    # That is luck, but correct code passes at any speed.
    case("cwd_race")
    os.chdir(DIRS[0])
    ended = ["pending", "pending"]
    seen = set()

    def getcwds():
        for i in range(50000):
            seen.add(os.getcwd())
        return ""

    def chdirs():
        for i in range(300):
            os.chdir(DIRS[i % 3])
        return ""

    def core1():
        ended[1] = tried(chdirs)

    _thread.start_new_thread(core1, ())
    ended[0] = tried(getcwds)
    wait(lambda: ended[1] != "pending", limit=False)
    check(ended == ["", ""], str(ended))
    # Only core 0 uses this set.
    check(seen <= set(DIRS), str(seen - set(DIRS))[:300])
    os.chdir("/")
    passed()
os.chdir("/")


# A plain name on the volume at "/", as on the badge, with no chdir().
case("plain_names")
root = volume(vfs.VfsLfs2, "/")
ONE, TWO = b"1" * 3000, b"2" * 500
write("one.txt", b"")
write("two.txt", TWO)
got = against(lambda: os.stat("one.txt"), lambda: read("two.txt"))
check(got == TWO, "read the other core's file: " + str(got)[:20])
got = against(lambda: os.stat("two.txt"), lambda: write("one.txt", ONE))
check(got is None and read("two.txt") == TWO, "wrote the other core's file: " + str(got))
check(read("one.txt") == ONE and not root.unlocked)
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

# One core at a time looks into the mount table and changes it.
case("mounts")
table = vfs.mount()
one = Volume()


def excluded(what, op):
    """op waits for the atomic section of core 1, and changes the table after it."""
    state = {"in": False, "done": False, "same": False, "end": False}
    before = vfs.mount()

    def core1():
        g.atomic(True)
        state["in"] = True
        wait(lambda: g.atomic_waits() or state["done"])
        state["same"] = g.atomic_waits() and vfs.mount() == before
        g.atomic(False)
        state["end"] = True

    _thread.start_new_thread(core1, ())
    check(wait(lambda: state["in"]), "core 1 did not start")
    op()
    state["done"] = True
    check(wait(lambda: state["end"]), "core 1 did not end")
    check(state["same"], what + " in the section of the other core")
    check(vfs.mount() != before, what + " did nothing")


def beaten(what, other, op, errno):
    """The other core does the same just before the section of op."""
    g.at_atomic(lambda: on_core1(other))
    try:
        op()
        got = None
    except OSError as e:
        got = e.errno
    check(g.hooked() and got == errno, what + " after the other core: " + str(got))


excluded("mount", lambda: vfs.mount(one, "/one"))
excluded("umount", lambda: vfs.umount("/one"))
check(vfs.mount() == table, "the table has changed")
beaten("mount", lambda: vfs.mount(one, "/one"), lambda: vfs.mount(Volume(), "/one"), 1)
check([fs for fs, at in vfs.mount() if at == "/one"] == [one], "two volumes in one place")
beaten("umount", lambda: vfs.umount("/one"), lambda: vfs.umount("/one"), 22)
check(vfs.mount() == table, "the table has changed")
passed()

# Both cores at work on both volumes.
case("both_work")
ended = ["pending", "pending"]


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
        ended[g.core()] = ""
    except Exception as e:
        ended[g.core()] = repr(e)


_thread.start_new_thread(work, ("core one", A))
work("core zero", B)
wait(lambda: ended[1] != "pending", limit=False)
check(ended == ["", ""], str(ended))
check(not fat.overlap and not lfs.overlap and not fat.unlocked and not lfs.unlocked, "a call without the lock")
passed()

# Both cores, with collections of both. Relative names on littlefs are garbage at once.
case("collect")
os.chdir(W)
ended = ["pending", "pending"]


def collects(name, data):
    try:
        for i in range(50):
            for p in (name, "/fat/" + name):
                write(p, data[i:])
                if read(p) != data[i:] or os.stat(p)[6] != len(data) - i:
                    raise ValueError("wrong bytes in " + p)
        ended[g.core()] = ""
    except Exception as e:
        ended[g.core()] = repr(e)


gc.collect()
gc.threshold(30000)
gc.enable()
free = gc.mem_free()
_thread.start_new_thread(collects, ("core one", A))
collects("core zero", B)
wait(lambda: ended[1] != "pending", limit=False)
gc.disable()
check(ended == ["", ""], str(ended))
check(free - gc.mem_free() < 1000000, "nothing was collected")
os.chdir("/")
passed()
print("fs_guard: ok")

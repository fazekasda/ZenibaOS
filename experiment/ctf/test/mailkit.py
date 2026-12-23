# SPDX-License-Identifier: Apache-2.0
#
# What mail.py, mailcuts.py and mailmem.py share: ctfkit's Bed with the
# worker of the package ctf and an instance of citizen in the foreground,
# both extensions attached, and a clock that the fixture moves.
import os

import shellkit
from ctfkit import Bed, Err, Proc, Sh, Sv, h, rp2

import vfs

shellkit.EXTRA = shellkit.EXTRA + ("zeniba_prefs", "zeniba_mailbox")
EPERM, ENOENT, EACCES = 1, 2, 13
EV_MAIL = 0x4231
FG, WK = 0, 1
RUNNING, HELD, STOPPING = 2, 3, 4
clock = [1000]
WRAP = 1 << 30  # of ticks_ms() on the badge


def later(ms):
    clock[0] = (clock[0] + ms) % WRAP


class Time:
    """time, as on the badge: this port's ticks go round much later."""

    @staticmethod
    def ticks_add(a, b):
        return (a + b) % WRAP

    @staticmethod
    def ticks_diff(a, b):
        return (a - b + WRAP // 2) % WRAP - WRAP // 2


class MailSv(Sv):
    def __init__(self):
        super().__init__()
        self.fg = [9, RUNNING, {}]  # generation, phase, modules

    def occupant(self, slot):
        return self.fg[0] if slot == FG else self.gen

    def phase(self, slot):
        return self.fg[1] if slot == FG else self.ph

    def modules(self, slot):
        return self.fg[2] if slot == FG else self.mods


class MailSh(Sh):
    """ctfkit's shell, for more than one extension and one page."""

    mode, dirty, _owner, idle = "app", False, None, 0

    def __init__(self):
        super().__init__()
        self.z = MailSv()
        self.procs[FG] = Proc(9, "citizen")
        self.all = []
        self.hooks = {"step": lambda: self.emit("step"), "notice": lambda n: self.emit("notice", n)}

    def on(self, event, fn):
        self.all.append((event, fn))

    def emit(self, event, *args):
        for name, fn in self.all:
            if name == event:
                fn(*args)

    def home(self, gen):
        """attach() wraps it. These fixtures hold the app by its phase."""

    def add_screen(self, mode, screen):
        self.page = screen

    def idle_ms(self):
        return self.idle


class MailBed(Bed):
    """One boot. Calling it makes a request of the worker, fg() a call of
    Citizen."""

    def __init__(self, accept=True, capacity=50):
        self.b = shellkit.boot()
        import zeniba_ctfstore
        import zeniba_mailbox
        import zeniba_shell

        zeniba_shell._ticks = lambda: clock[0]
        zeniba_mailbox.time, zeniba_mailbox._diff = Time, Time.ticks_diff
        self.cs, self.mb = zeniba_ctfstore, zeniba_mailbox
        self.sh = MailSh()
        self.cs.attach(self.sh)
        self.mb.attach(self.sh)
        self.sh.step()
        self.st = self.sh.z.mods["zeniba_ctfstore"]
        self.box = self.sh.z.fg[2]["zeniba_mailbox"]
        if capacity:
            self("mail_limit", accept, capacity)

    def fg(self, name, *args):
        try:
            return getattr(self.box, name)(*args)
        except OSError as e:
            return Err(e.errno)

    failed = staticmethod(lambda e: Err(e.errno))

    def new_app(self, gen=10):
        """Another instance of Citizen."""
        z = self.sh.z
        z.fg = [gen, RUNNING, {}]
        self.sh.procs[FG] = Proc(gen, "citizen")
        self.sh.hooks["notice"](None)
        self.sh.step()
        self.box = z.fg[2]["zeniba_mailbox"]


def sub(n):
    return "%016x" % n


def messages(b):
    """What the volume holds, oldest first, without an unlock:
    [(mid, unread, note, contact), ...], or the errno."""
    try:
        return [(m[0], m[1]) + b.mb._message(m[0]) for m in reversed(b.mb._list(0, 99))]
    except OSError as e:
        return e.errno


def pin(b):
    """The PIN's record, or None."""
    return b.cs.mailbox()[b.cs.PIN]


def files():
    """The message files on the volume."""
    try:
        return sorted(int(e[0][2:]) for e in os.ilistdir("/zeniba/mail") if e[0].startswith("m-"))
    except OSError:
        return []


def holds(p, word):
    """Whether the bytes of partition p have word somewhere."""
    size = 1 << 16
    return any(word in bytes(memoryview(rp2.FLASH)[a:min(a + size + len(word), p[0] + p[1])])
               for a in range(p[0], p[0] + p[1], size))


def fill(left):
    """Leaves at most left free blocks on the private volume."""
    size = max(1, os.statvfs("/")[3] - left - 8)
    while os.statvfs("/")[3] > left:
        with open("/fill%d" % len(os.listdir("/")), "wb") as f:
            for _ in range(size):
                f.write(b"z" * 4096)
        size = 1


_saved = bytearray(len(rp2.FLASH))  # once: the heap has no room for many


def save():
    """Unmounts and keeps the flash for load()."""
    h.down()
    _saved[:] = rp2.FLASH


def load():
    h.down()
    rp2.FLASH[:] = _saved


def again(b):
    """load() for the private volume, then remount()."""
    a, n = h.PRIVATE
    memoryview(rp2.FLASH)[a:a + n] = memoryview(_saved)[a:a + n]
    remount(b)


def remount(b):
    """A boot that keeps b's modules, which is much faster than another
    MailBed. What they have in RAM starts anew."""
    for p in sorted(h.points(), key=len, reverse=True):
        vfs.umount(p)
    b.b.zs._mount(b.b.zs._bdev(), "/")
    b.b.zv.mount_boot()
    b.cs._unread[0], b.cs._swept[0], b.mb._until[0] = None, False, None
    b.box.lock()

# SPDX-License-Identifier: Apache-2.0
#
# What store.py and cuts.py share: a stand-in for the shell that holds one
# worker of the package ctf, on the real FAT and littlefs drivers with the
# fake rp2.Flash. Bed is one boot; calling it makes one request, runs one
# step and takes the result.
import os
import sys

import shellkit
from shellkit import h, rp2, zdc

import vfs

shellkit.EXTRA = shellkit.EXTRA + ("zeniba_ctfstore",)
EIO, EAGAIN, EBUSY, ENODEV, EINVAL, ENOSPC, ESTALE = 5, 11, 16, 19, 22, 28, 116
EV_STORE = 0x4230
JSON, NEW, WWW = "apps/ctf/settings.json", "apps/ctf/settings.new", "apps/ctf/www/"
FILES = {"apps/ctf/app.json": b'{"worker": "worker.py"}', "apps/ctf/worker.py": b""}
RULES = [["lease", 10], ["cache", 20], ["route", 30]]
ONE = b'{"version": 1, "season": "one"}'
TWO = b'{"version": 1, "season": "two", "note": "\xc3\xa9"}'
ADA, BOB = ["ada", ["lease"]], ["bob", ["lease"]]


def _must():
    """What a mutant's failing check must mention, from the line that its
    table adds to the module, or None."""
    for name in ("zeniba_ctfstore.py", "zeniba_mailbox.py"):
        with open(sys.argv[1] + "/" + name) as f:
            f.readline()
            line = f.readline()
        if line.startswith("# must: "):
            return line[8:-1]
    return None


MUST = _must()


def check(ok, text):
    """A mutant has shown what it must with its first such failure, and the
    rest of the fixture would only take time."""
    h.check(ok, text)
    if not ok and MUST and MUST in text:
        sys.exit(1)


class Sv:
    """The part of _zeniba the module uses, for one worker."""

    def __init__(self):
        self.gen, self.ph, self.full = 7, 2, 0
        self.posts, self.mods = [], {}

    def occupant(self, slot):
        return self.gen if slot == 1 else 0

    def phase(self, slot):
        return self.ph if slot == 1 else 0

    def modules(self, slot):
        return self.mods if slot == 1 else None

    def post(self, slot, gen, kind, arg):
        if self.full:
            self.full -= 1
            return -5
        self.posts.append((slot, gen, kind, arg))
        return 0


class Proc:
    def __init__(self, gen, pkg_id):
        self.gen, self.pkg_id = gen, pkg_id


class Sh:
    runtime = True

    def __init__(self):
        self.z = Sv()
        self.procs = [None, Proc(7, "ctf")]
        self.hooks, self.lines = {}, []

    def on(self, event, fn):
        self.hooks[event] = fn

    def log(self, s):
        self.lines.append(s)

    def step(self):
        try:
            self.hooks["step"]()
        except Exception as e:  # noqa: BLE001 - as Shell.emit() does
            self.lines.append("step hook raised %r" % (e,))


class Err(Exception):
    pass


class Bed:
    """One boot with a worker that has its Store."""

    def __init__(self):
        self.b = shellkit.boot()
        self.cs = sys.modules["zeniba_ctfstore"]
        self.sh = Sh()
        self.cs.attach(self.sh)
        self.sh.step()
        self.st = self.sh.z.mods["zeniba_ctfstore"]

    def __call__(self, name, *args):
        """The value of one request, or its errno, or "ValueError"."""
        try:
            n = getattr(self.st, name)(*args)
        except OSError as e:
            return Err(e.errno)
        return self.run(n)

    def run(self, n):
        """The same for a request that is already made."""
        try:
            self.sh.step()
            return self.st.result(n)
        except OSError as e:
            return Err(e.errno)
        except ValueError:
            return Err("ValueError")


def err(r):
    return r.args[0] if isinstance(r, Err) else None


def stored(name):
    """The bytes on the public flash, read through a second mount."""
    vfs.mount(vfs.VfsFat(rp2.Raw(h.PUBLIC[0], h.PUBLIC[1])), "/host")
    try:
        return h.read("/host/" + name)
    except OSError:
        return None
    finally:
        vfs.umount("/host")


def usb(name, data):
    """An edit in disk mode: with nothing mounted, as after a reboot."""
    h.down()
    vfs.mount(vfs.VfsFat(rp2.Raw(h.PUBLIC[0], h.PUBLIC[1])), "/host")
    try:
        if data is None:
            os.remove("/host/" + name)
        else:
            with open("/host/" + name, "wb") as f:
                f.write(data)
    finally:
        vfs.umount("/host")


def case(name, files=None):
    h.case(name)
    f = dict(FILES)
    f.update(files or {})
    h.make_vendor_fat(f, shellkit.dirs_of(f))


def writes(fn):
    c0 = (rp2.counts["erase"], rp2.counts["program"])
    r = fn()
    return r, (rp2.counts["erase"] - c0[0], rp2.counts["program"] - c0[1])


def players(bed, name="s1"):
    r = bed("season", name)
    return err(r) or r["players"]

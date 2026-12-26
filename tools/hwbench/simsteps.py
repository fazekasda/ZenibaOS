# SPDX-License-Identifier: Apache-2.0
"""The steps of the badge and emulator comparison (task E21), in the order in
which they are recorded. docs/emulator-badge-comparison.md explains them.

A step is a function that takes the recorder (simrecord.py). It does the same on
the badge and in the emulator and leaves in the step's record:

    console   {part: [lines]}   every line the badge printed in that part
    state     what the badge's own Python reads back
    facts     what the recorder found out itself
    screens   the pictures of the emulator, or the person's answers

The groups set their own start state, so that a recording can go on at the
first step of any group. No step makes a soft reset, except SOFT, whose only
purpose it is.
"""

import base64
import os
import random

import cutloop
from simsides import sha256

REPOSITORY = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# Both clocks get this time before each boot that is compared, so that the
# screens show nearly the same time.
CLOCK = "2026-12-25 12:00:00"
# The file whose copy is cut. A badge took about 1 MB/s or less in session 2.
CUT_BYTES = 9 << 20
CUTS = 3  # the power cuts of H8.1
TRANSFER = 1 << 18
WIFI_KEY = "synthetic-key-9"
# The two broken files of the emulator's host check (tools/sim/host_walks.py).
BROKEN_WIFI = (
    ("cut", b'{"v": 1, "networks": ['),
    ("field", b'{"v": 1, "selected": "lab-net", "networks": [{"ssid": "lab-net", "password": "%s"}]}' % WIFI_KEY.encode()),
)

# ---- the button presses: (button, what the screen then shows) ----

WALKS = {
    "SMOKE.1": (
        ("a", "the clock, 12:00 or a little later"),
        ("home", "the launcher, clock selected, A RESUME at the bottom"),
    ),
    "H4.02a": (
        ("up", "the launcher, page 2, Storage and recovery selected"),
        ("a", "RECOVERY, with Settings: unmounted, USB disk mode selected"),
        ("down", "Format the app volume selected"),
        ("down", "Format settings volume selected"),
        ("a", "ERASE? SETTINGS 0/3"),
        ("b", "1/3"),
        ("b", "2/3"),
        ("c", "RECOVERY: Cancelled: nothing was written."),
    ),
    "H4.02b": (
        ("up", "the launcher, page 2, Storage and recovery selected"),
        ("a", "RECOVERY, USB disk mode selected"),
        ("down", "Format the app volume selected"),
        ("down", "Format settings volume selected"),
        ("a", "ERASE? SETTINGS 0/3"),
        ("b", "1/3"),
        ("b", "2/3"),
        ("b", "the launcher: Boot apps and preferences erased. Apps kept."),
    ),
    "H5.02": (
        ("down", "Minutely selected"),
        ("down", "Processes selected"),
        ("down", "Settings selected"),
        ("a", "SETTINGS, Wi-Fi selected"),
        ("up", "System selected"),
        ("up", "Boot apps selected"),
        ("a", "BOOT APPS, FG: none selected"),
        ("a", "FG: clock"),
        ("down", "WK: none selected"),
        ("b", "WK: minutely"),
        ("down", "Save selected"),
        ("a", "Saved; applies at the next boot."),
    ),
    "H5.07b": (
        ("home", "the launcher, clock selected, A RESUME at the bottom"),
        ("down", "Minutely selected"),
        ("down", "Processes selected"),
        ("down", "Settings selected"),
        ("down", "Files selected"),
        ("a", "FILES, apps/ selected"),
        ("a", "/system/apps, the row .. selected"),
        ("down", "clock/ selected"),
        ("down", "minutely/ selected"),
        ("b", "DELETE? minutely, Stops first: worker"),
        ("a", "the launcher: Deleted minutely"),
    ),
    "H5.05": (("home", "the launcher, clock selected, A RESUME at the bottom"),),
    "H5.06": (
        ("down", "Minutely selected"),
        ("down", "Processes selected"),
        ("a", "PROCESSES: FG clock held, WK Minutely running"),
        ("down", "WK Minutely selected"),
        ("b", "WK free, Stopped #1"),
    ),
    "H5.07": (
        ("home", "the launcher, Processes selected"),
        ("down", "Settings selected"),
        ("down", "Files selected"),
        ("a", "FILES, apps/ selected"),
        ("a", "/system/apps, the row .. selected"),
        ("down", "clock/ selected"),
        ("down", "minutely/ selected"),
        ("b", "DELETE? minutely, Nothing of it is running."),
        ("a", "the launcher: Deleted minutely"),
    ),
    "H5.09": (
        ("up", "the launcher, page 2, Storage and recovery selected"),
        ("up", "USB disk mode selected"),
    ),
    "H8.4": (
        ("home", "the launcher, Caf? selected, incompatible"),
        ("a", "Rename this folder"),
        ("down", "CLOCK selected"),
        ("down", "Disk test selected"),
        ("a", "a green bar, DISK TEST and 3cf6043b"),
        ("home", "the launcher, Disk test selected"),
        ("down", "Processes selected"),
        ("down", "Settings selected"),
        ("a", "SETTINGS, Wi-Fi selected"),
        ("a", "WI-FI, Status selected"),
        ("down", "Saved file malformed selected, wifi.json: not JSON"),
        ("home", "the launcher, Settings selected"),
        ("down", "Files selected"),
        ("a", "FILES, apps/ selected, wifi.json in the list"),
        ("a", "/system/apps, the row .. selected"),
        ("down", "Caf?/ selected"),
        ("a", "Name not readable"),
    ),
}

# ---- what runs at the badge's prompt ----

STATE = r"""
import gc
free = gc.mem_free()
import binascii, hashlib, json, os
import _zeniba, zeniba_settings, zeniba_storage, zeniba_volumes
def text(name):
    return ''.join(chr(c) if 32 < c < 127 else '\\x%02x' % c for c in name)
def files(folder, out):
    for entry in os.ilistdir(folder):
        path = folder + (b'' if folder == b'/' else b'/') + entry[0]
        if entry[1] & 0x4000:
            if path != b'/system':
                out[text(path) + '/'] = 'folder'
                files(path, out)
        else:
            h = hashlib.sha256()
            with open(path, 'rb') as f:
                while True:
                    b = f.read(4096)
                    if not b:
                        break
                    h.update(b)
            out[text(path)] = binascii.hexlify(h.digest()).decode()
    return out
def files_of(folder):
    try:
        return files(folder, {})
    except OSError as e:
        return repr(e)
try:
    slots = [_zeniba.occupant(0), _zeniba.occupant(1), _zeniba.phase(0), _zeniba.phase(1)]
    stats = _zeniba.stats()
    counts = [list(stats['launches']), list(stats['stops'])]
except RuntimeError as e:
    # The supervisor has no runtime before the first app is started.
    if e.args != ('call init() first',):
        raise
    slots = counts = 'no app was started'
selection = zeniba_settings.load()
print('STATE ' + json.dumps({
    'selection': [selection[k] for k in ('foreground', 'worker', 'source', 'reason')],
    'volumes': zeniba_volumes.report(),
    'slots': slots,
    'starts and stops': counts,
    'public files': files_of(b'/system'),
    'private files': files_of(b'/'),
    'free memory': free}))
"""

SETTINGS_PARTITION = """
import binascii, hashlib, zeniba_storage
d, h, b = zeniba_storage._bdev(), hashlib.sha256(), bytearray(4096)
for i in range(zeniba_storage.PRIVATE_BYTES // 4096):
    d.readblocks(i, b)
    h.update(b)
print('PRIVATE ' + binascii.hexlify(h.digest()).decode())
"""
ERASE_SETTINGS = """
import zeniba_storage
d = zeniba_storage._bdev()
for i in range(zeniba_storage.PRIVATE_BYTES // 4096):
    d.ioctl(6, i)
print('erased')
"""
# Not erased, and not a volume: the badge does not format it by itself.
SPOIL_SETTINGS = """
import zeniba_storage
zeniba_storage._bdev().writeblocks(0, b'\\x5a' * 8192)
print('spoiled')
"""
SET_CLOCK = "import _zeniba_board\nprint(_zeniba_board.rtc_set(%r))"
SAVE = "import zeniba_settings\nzeniba_settings.save(%r, %r)"

SEND = """
import binascii, hashlib, random
random.seed(7)
h = hashlib.sha256()
for i in range(%d // 48):
    b = bytes(random.getrandbits(8) for j in range(48))
    h.update(b)
    print('T ' + binascii.b2a_base64(b).decode().strip())
print('SHA ' + binascii.hexlify(h.digest()).decode())
"""
RECEIVE = """
import sys, hashlib, binascii, micropython, os
micropython.kbd_intr(-1)
n = %d
f = open('/system/cmp.bin', 'wb')
print('ready for ' + 'input')
while n:
    k = min(n, 4096)
    d = sys.stdin.buffer.read(k)
    f.write(d)
    n -= k
    print('left %%d' %% n)
f.close()
micropython.kbd_intr(3)
h = hashlib.sha256()
with open('/system/cmp.bin', 'rb') as f:
    while True:
        d = f.read(4096)
        if not d:
            break
        h.update(d)
os.remove('/system/cmp.bin')
print('SHA ' + binascii.hexlify(h.digest()).decode())
"""
ENDLESS = "while True:\n    print('x' * 60)\n"

# ---- what is on the drive ----


def start_drive():
    """The clock and minutely, the apps of the emulator's checks."""
    return [("clear",)] + [("tree", os.path.join(REPOSITORY, "apps", name), "apps/" + name)
                           for name in ("clock", "minutely")]


def test_app(name="apps/disktest"):
    """The app of the emulator's disk test. Its data is made here, as
    tools/sim/usbipcheck.nix makes it."""
    r = random.Random(12)
    return [("tree", os.path.join(REPOSITORY, "tools", "sim", "disktest"), name)] + [
        ("file", r.randbytes(60 << 10), "%s/assets/data%d.bin" % (name, i)) for i in range(4)]


def clock_file():
    with open(os.path.join(REPOSITORY, "apps", "clock", "main.py"), "rb") as f:
        return f.read()


# ---- the groups ----


def smoke(r):
    with r.step("SMOKE.1"):
        r.run(ERASE_SETTINGS)
        r.boot()
        r.look("the launcher, clock selected, with minutely below it")
        r.walk("SMOKE.1")
        r.probe()
        r.run("f = open('/smoke.txt', 'w')\nf.write('kept-7391')\nf.close()\n" + SAVE % (None, None))
    with r.step("SMOKE.2"):
        r.boot()
        r.look("the launcher, clock selected")
        r.probe()
        r.run("import os\nos.remove('/smoke.txt')")


def serial(r):
    """At the prompt that SMOKE.2 left."""
    with r.step("USB.1"):
        lines = r.run(SEND % TRANSFER).splitlines()
        data = b"".join(base64.b64decode(x[2:]) for x in lines if x.startswith("T "))
        r.fact("bytes that arrived", len(data))
        r.fact("SHA-256 of them", sha256(data))
        r.fact("the badge computed the same SHA-256", r.tagged(lines, "SHA") == sha256(data))
        data = random.Random(13).randbytes(TRANSFER)
        lines = r.feed(RECEIVE % TRANSFER, "ready for input", data, "SHA ")
        r.fact("a file sent to the badge has the right SHA-256", r.tagged(lines, "SHA") == sha256(data))
        r.fact("Ctrl-C stops endless output", r.endless(ENDLESS))


def settings_volume(r):
    with r.step("H4.02a"):
        r.run(SPOIL_SETTINGS)
        before = r.tagged(r.run(SETTINGS_PARTITION).splitlines(), "PRIVATE")
        r.boot()
        r.look("the launcher, clock selected: No default app set.")
        r.walk("H4.02a")
        r.probe()
        r.fact("the settings partition is unchanged",
               r.tagged(r.run(SETTINGS_PARTITION).splitlines(), "PRIVATE") == before)
    with r.step("H4.02b"):
        r.boot()
        r.walk("H4.02b")
        r.probe()


def boot_apps(r):
    with r.step("H5.02"):
        r.run(SAVE % (None, None))
        r.boot()
        r.walk("H5.02", r"boot apps saved ")
        r.probe()


def recovery(r):
    r.run(SAVE % ("clock", "minutely"))
    with r.step("H4.03"):
        r.hold_c()
        r.look("the recovery screen: C was held at start")
        r.probe()
    with r.step("SOFT"):
        r.soft_reset()


def wearer(r):
    r.run(SAVE % ("clock", "minutely"))
    with r.step("H5.03"):
        r.boot()
        r.look("the clock, the seconds advancing")
    with r.step("H5.07b"):
        r.walk("H5.07b", r"deleted package minutely")
        r.probe()
    with r.step("H5.01"):
        r.drive([("tree", os.path.join(REPOSITORY, "apps", "minutely"), "apps/minutely")])
        r.run(SAVE % ("clock", "minutely"))
        r.boot()
    with r.step("H5.05"):
        r.walk("H5.05", r"procman: Home gen=")
    with r.step("H5.06"):
        r.walk("H5.06", r"worker Minutely stopped")
    with r.step("H5.07"):
        r.walk("H5.07", r"deleted package minutely")
        r.probe()
    with r.step("H5.08"):
        r.boot()
        r.probe()


def broken_app(r):
    whole = clock_file()
    r.run(SAVE % ("clock", None))
    with r.step("H5.09"):
        r.drive([("file", whole[:len(whole) // 2], "apps/clock/main.py")])
        r.boot()
        r.look("the launcher: clock failed to start: AttributeError")
        r.walk("H5.09")
        r.probe()
        r.fact("main.py on the drive is the first half", r.digest("/system/apps/clock/main.py") == sha256(
            whole[:len(whole) // 2]))
    with r.step("H5.12"):
        r.drive([("file", whole, "apps/clock/main.py")])
        r.boot()
        r.look("the clock, the seconds advancing")
        r.probe()
        r.fact("main.py on the drive is whole", r.digest("/system/apps/clock/main.py") == sha256(whole))


def host_format(r):
    r.run(SAVE % ("clock", None))
    before = r.tagged(r.run(SETTINGS_PARTITION).splitlines(), "PRIVATE")
    with r.step("H8.3"):
        r.drive([("format",)])
        r.boot()
        r.look("the launcher without a package: foreground 'clock' is missing")
        r.probe()
        r.fact("the settings partition is unchanged",
               r.tagged(r.run(SETTINGS_PARTITION).splitlines(), "PRIVATE") == before)


def names(r):
    r.run(SAVE % ("clock", None))
    clock = os.path.join(REPOSITORY, "apps", "clock")
    content = [("clear",), ("tree", clock, "apps/Café"), ("tree", clock, "apps/CLOCK")] + test_app()
    with r.step("H8.4"):
        r.drive(content + [("file", BROKEN_WIFI[0][1], "wifi.json")])
        r.boot()
        r.walk("H8.4")
        r.probe()
    with r.step("H8.6"):
        r.drive([("file", BROKEN_WIFI[1][1], "wifi.json")])
        r.boot()
        r.look("the clock, the seconds advancing")
        r.probe()


def cut_copy(r):
    r.run(SAVE % ("clock", None))
    with r.step("H8.2"):
        # The interrupted copy is made again over what is left of it.
        data = random.Random(14).randbytes(CUT_BYTES)
        r.drive([("file", data, "cut.bin"), ("remove", "wifi.json"), ("remove", "apps"),
                 ("tree", os.path.join(REPOSITORY, "apps", "clock"), "apps/clock")] + test_app(), cut=(data, "cut.bin"))
        r.boot()
        r.probe()
        r.fact("the repeated copy is whole on the badge", r.digest("/system/cut.bin") == sha256(data))


def pair(r):
    """Only with --pair-drive, the output of `nix build .#ctf-drive`."""
    if not r.pair_drive:
        return
    with r.step("PAIR"):
        r.drive([("clear",), ("tree", os.path.join(r.pair_drive, "apps"), "apps")])
        r.run(SAVE % ("citizen", "ctf"))
        r.boot()
        r.look("Citizen's name card")
        r.probe()


def power(r):
    with r.step("H8.1"):
        r.drive(start_drive())
        r.boot()
        r.no_battery()
        results = []
        for number in range(1, CUTS + 1):
            results.append(r.cut_save(number, cutloop))
        r.fact("cuts", len(results))
        r.fact("saves were made before each cut", all(x["saves"] > 0 for x in results))
        r.fact("the last selection saved or the one being saved, after each cut", all(x["ok"] for x in results))
        r.fact("private volume after each cut", sorted({x["private"] for x in results}))
        r.note("cuts", results)


# ---- what each step must show ----
#
# Two sides that fail in the same way are equal, so equal is not enough. Each
# step names what it must show. `state` has the parts of STATE, and "packages"
# for the folders in /system/apps. A value in ANY(...) is one of several.
# "restarts" has the parts in which the port closes, and how often, if
# restarts() does not know them. "crashes" would name the exceptions that a
# step prints on purpose. None does today.


class ANY(tuple):
    def __new__(cls, *values):
        return tuple.__new__(cls, values)


ABSENT = "(absent)"  # a value that the record does not have
NO_APP = "no app was started"
NOTHING_SAVED = [None, None, "default", "no saved selection"]
BOTH = ["clock", "minutely", "saved", ""]
CLOCK_ALONE = ["clock", None, "saved", ""]
CLOCK_STARTED = r"^ZenibaOS: foreground clock launched as instance 1$"
WORKER_STARTED = r"^ZenibaOS: worker Minutely spawned as instance 1$"
SHELL = r"^ZenibaOS: launcher: 2 packages"
DISK_MODE = {"disk mode": [r"^ZenibaOS: USB disk mode\. The computer now owns"]}


def state(selection, packages, private="mounted", slots=NO_APP, counts=NO_APP, wifi="absent"):
    return {"selection": selection, "packages": packages, "volumes / public": "mounted",
            "volumes / private": private, "volumes / wifi_file": wifi, "slots": slots, "starts and stops": counts}


EXPECT = {
    "SMOKE.1": {
        "console": {"boot": [SHELL], "buttons": [CLOCK_STARTED, r"^ZenibaOS: procman: Home gen=1 "]},
        "state": state(NOTHING_SAVED, ["clock", "minutely"], "formatted", [1, 0, 3, 0], [[1, 0], [0, 0]]), "looks": 1},
    "SMOKE.2": {
        "console": {"boot": [r"boot selection foreground=None worker=None \(saved\)", SHELL]},
        "state": dict(state([None, None, "saved", ""], ["clock", "minutely"]), **{
            "private files / /smoke.txt": sha256(b"kept-7391")}), "looks": 1},
    "USB.1": {"facts": {
        "bytes that arrived": TRANSFER // 48 * 48, "the badge computed the same SHA-256": True,
        "a file sent to the badge has the right SHA-256": True, "Ctrl-C stops endless output": True}},
    "H4.02a": {
        "console": {"boot": [r"private volume not mounted", SHELL], "buttons": []},
        "state": state([None, None, "default", "private volume not mounted"], ["clock", "minutely"], "unmounted"),
        "facts": {"the settings partition is unchanged": True}, "looks": 1},
    "H4.02b": {
        "console": {"boot": [r"private volume not mounted", SHELL], "buttons": [SHELL]},
        "state": state(NOTHING_SAVED, ["clock", "minutely"], "formatted")},
    "H5.02": {
        "console": {"boot": [SHELL], "buttons": [r"^ZenibaOS: boot apps saved foreground='clock' worker='minutely'$"]},
        "state": state(BOTH, ["clock", "minutely"])},
    "H4.03": {
        "console": {"boot with C held": [r"^ZenibaOS: recovery gesture \(C held\): saved apps not started$"]},
        "state": state(BOTH, ["clock", "minutely"]), "looks": 1},
    "SOFT": {
        "console": {"soft reset": []},
        "restarts": {"soft reset": ANY(ABSENT, 1)},
        "facts": {"after the soft reset": ANY("started the shell again", "restarted the whole badge"),
                  "soft reset: the port is there at the end": True, "soft reset: error": "none"}},
    "H5.03": {
        "console": {"boot": [r"boot selection foreground='clock' worker='minutely' \(saved\)", WORKER_STARTED,
                             CLOCK_STARTED]}, "looks": 1},
    "H5.07b": {
        "console": {"buttons": [r"^ZenibaOS: worker Minutely stopped$", r"^ZenibaOS: deleted package minutely$"]},
        "state": state(CLOCK_ALONE, ["clock"], slots=[1, 0, 3, 0], counts=[[1, 1], [0, 1]])},
    "H5.01": {"console": dict(DISK_MODE, boot=[WORKER_STARTED, CLOCK_STARTED]), "looks": 1},
    "H5.05": {"console": {"buttons": [r"^ZenibaOS: procman: Home gen=1 "]}},
    "H5.06": {"console": {"buttons": [r"^ZenibaOS: worker Minutely stopped$"]}},
    "H5.07": {
        "console": {"buttons": [r"^ZenibaOS: deleted package minutely$"]},
        "state": state(CLOCK_ALONE, ["clock"], slots=[1, 0, 3, 0], counts=[[1, 1], [0, 1]])},
    "H5.08": {
        "console": {"boot": [r"boot selection foreground='clock' worker=None \(saved\)", CLOCK_STARTED]},
        "state": state(CLOCK_ALONE, ["clock"], slots=[1, 0, 2, 0], counts=[[1, 0], [0, 0]])},
    "H5.09": {
        "console": dict(DISK_MODE, boot=[r"^ZenibaOS: foreground clock failed to start: \w"], buttons=[]),
        "state": state(CLOCK_ALONE, ["clock"], slots=[0, 0, 0, 0], counts=[[1, 0], [1, 0]]),
        "facts": {"main.py on the drive is the first half": True}, "looks": 2},
    "H5.12": {
        "console": dict(DISK_MODE, boot=[CLOCK_STARTED]),
        "state": state(CLOCK_ALONE, ["clock"], slots=[1, 0, 2, 0], counts=[[1, 0], [0, 0]]),
        "facts": {"main.py on the drive is whole": True}, "looks": 2},
    "H8.3": {
        "console": dict(DISK_MODE, boot=[r"foreground 'clock' is missing", r"^ZenibaOS: launcher: 0 packages"]),
        "state": state(CLOCK_ALONE, []), "facts": {"the settings partition is unchanged": True}, "looks": 2},
    "H8.4": {
        "console": dict(DISK_MODE, boot=[r"wifi\.json: not JSON", r"^ZenibaOS: foreground CLOCK launched as instance 1$",
                                         r"Wi-Fi stays off \(malformed\)"],
                        buttons=[r"^ZenibaOS: foreground Disk test launched as instance 2$"]),
        "state": state(CLOCK_ALONE, ["CLOCK", "Caf\\x82", "disktest"], slots=[2, 0, 3, 0],
                       counts=[[2, 0], [1, 0]], wifi="present"), "looks": 1},
    "H8.6": {
        "console": dict(DISK_MODE, boot=[r"wifi\.json: network 1: unknown field", r"Wi-Fi stays off \(malformed\)",
                                         r"^ZenibaOS: foreground CLOCK launched as instance 1$"]),
        "state": state(CLOCK_ALONE, ["CLOCK", "Caf\\x82", "disktest"], slots=[1, 0, 2, 0],
                       counts=[[1, 0], [0, 0]], wifi="present"),
        "looks": 2},
    "H8.2": {
        "console": dict(DISK_MODE, boot=[CLOCK_STARTED]),
        "state": state(CLOCK_ALONE, ["clock", "disktest"], slots=[1, 0, 2, 0], counts=[[1, 0], [0, 0]]),
        "facts": {"the repeated copy is whole on the badge": True}, "looks": 1},
    "PAIR": {
        "console": dict(DISK_MODE, boot=[r"^ZenibaOS: worker CTF Controls spawned as instance 1$",
                                         r"^ZenibaOS: foreground Model Citizens launched as instance 1$"]),
        "state": state(["citizen", "ctf", "saved", ""], ["citizen", "ctf"], slots=[1, 1, 2, 2],
                       counts=[[1, 1], [0, 0]]), "looks": 2},
    "H8.1": {
        "console": dict(DISK_MODE, boot=[SHELL]),
        "restarts": {"saves, cut and boot %d" % n: 1 for n in range(1, CUTS + 1)},
        "facts": {"cuts": CUTS, "saves were made before each cut": True,
                  "the last selection saved or the one being saved, after each cut": True,
                  "private volume after each cut": ["('mounted', '')"]}, "looks": 1},
}


def restarts(id):
    """{part: how often the port closes in it}. In every other part it must
    not close at all: that is a restart which nobody asked for."""
    want = EXPECT.get(id, {})
    out = {part: 1 for part in ("boot", "boot with C held", "disk mode") if part in want.get("console", {})}
    if "disk mode" in out:
        out["boot after the drive"] = 1
    out.update(want.get("restarts", {}))
    return out


# Lines that no step may show, also when both sides have them.
CRASHES = (r"\bTraceback\b", r"(?i)\bpanic\b", r"(?i)\bguru meditation\b", r"(?i)\bhalt(ed)?\b", r"\bFATAL\b",
           r"; rebooting$", r"the watchdog rebooted")
# The parts in which the recorder types at the prompt. Its Ctrl-C ends the
# shell with a traceback of this exception.
TYPED = ("the start of the recording", "at the prompt", "between the steps", "a file sent to the badge",
         "endless output", "saves, cut and boot")
CTRL_C = "KeyboardInterrupt"


# ---- the table ----


class Step:
    def __init__(self, id, title, seconds, not_compared=(), other=0, cables=0):
        self.id, self.title = id, title
        self.seconds = seconds  # an estimate of the badge's time
        self.not_compared = tuple(not_compared)
        # Presses that are not in WALKS: C and RESET, or RESET alone.
        self.other = other
        self.cables = cables  # the USB cable pulled out or plugged in

    @property
    def presses(self):
        return self.other + len(WALKS.get(self.id, ()))


USB_COPY = ("The copy over USB itself and the boot lines after the eject. The emulator's drive is changed as a file while "
            "it is off, and its clock is unset after that. The next boot is compared.")

GROUPS = (
    (smoke, (
        Step("SMOKE.1", "First boot on an erased settings volume, the clock, HOME", 60),
        Step("SMOKE.2", "Restart and second boot: what was saved is there", 30),
    )),
    (serial, (Step("USB.1", "USB serial: 256 KiB each way, Ctrl-C stops endless output", 30,
                   ("Speed.", "A reader that does not read: hwbench always reads.")),)),
    (settings_volume, (
        Step("H4.02a", "Format settings volume: two presses of B and C erase nothing", 75),
        Step("H4.02b", "Format settings volume: three presses of B", 60),
    )),
    (boot_apps, (Step("H5.02", "Boot apps: clock and minutely", 75),)),
    (recovery, (
        Step("H4.03", "H4.03 and H5.11: C held at reset, nothing starts", 40, other=2),
        Step("SOFT", "EXTRA: a soft reset after a recovery boot", 40,
             ("Nothing is left out. No badge has done this step with this image.",)),
    )),
    (wearer, (
        Step("H5.03", "Both saved apps start", 20, ("Wi-Fi join: the drive has no wifi.json.",)),
        Step("H5.07b", "H5.07 with the worker running: delete minutely", 65),
        Step("H5.01", "Copy minutely back to the drive", 50, (USB_COPY,)),
        Step("H5.05", "HOME, the clock held", 15),
        Step("H5.06", "Processes stops the worker", 35, ("That no request follows: there is no network.",)),
        Step("H5.07", "Files deletes the minutely package", 60),
        Step("H5.08", "Restart: the clock alone", 20),
    )),
    (broken_app, (
        Step("H5.09", "H5.09 and H5.10: a clock cut in half", 80, (USB_COPY,)),
        Step("H5.12", "H5.12 and H5.13: the clock repaired", 60, (USB_COPY,)),
    )),
    (host_format, (Step("H8.3", "The computer formats the drive", 50, (
        USB_COPY, "The format tool: udisks on the badge, mkfs.fat -S 4096 in the emulator.")),)),
    (names, (
        Step("H8.4", "Café, CLOCK and a malformed wifi.json", 150, (USB_COPY,)),
        Step("H8.6", "A wifi.json with an unknown field", 50, (
            USB_COPY, "The Wi-Fi page with this file. No one looks at it. H8.4 shows the page with the other file.")),
    )),
    (cut_copy, (Step("H8.2", "The cable pulled during a copy, then the copy made again", 130, (
        USB_COPY, "The cut. The emulator has no cable to pull in this set-up. Only the badge's own record shows "
                  "whether it stayed in disk mode. Compared is the same file copied again."), cables=2),)),
    (pair, (Step("PAIR", "Two apps that load at the same time, one on each core", 60, (
        USB_COPY, "The PSRAM delay, which the emulator's own check sets.")),)),
    (power, (Step("H8.1", "Power cut during selection saves", 150, (
        USB_COPY, "The cut. The badge loses its power, the emulator gets RESET, which never stops a flash operation half "
                  "way. The boot lines after a cut: without a battery the badge's clock is unset. Compared is the "
                  "rule that the old or the new selection is there."), cables=6),)),
)
STEPS = tuple(step for _, steps in GROUPS for step in steps)
BY_ID = {step.id: step for step in STEPS}

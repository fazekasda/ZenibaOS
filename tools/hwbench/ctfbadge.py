# SPDX-License-Identifier: Apache-2.0
"""The badge's side of ctfbench (CTF22): the console, the buttons and the
backup.

The console is read by this process and kept in memory only, because the
Wi-Fi key passes over it. There is no serial log file, unlike serialmux.

**Buttons.** `PAD` is a script for the raw REPL. It builds the firmware's
shell as the frozen main.py does, runs its loop and presses a button by
pulling its pin low, so the press takes the button's whole path (the same way
as PADTAP and DOWNTIME in badgecode.py). It answers one character from the
host with one line `PAD {...}` about what is on the screen. The app's own
state is read through `_zeniba.modules()`. `Hands` asks a person instead and
leaves the badge's own main.py running.
"""

import base64
import glob
import hashlib
import json
import os
import select
import termios
import threading
import time
import tty

import logparse
import repl

# -- the console ------------------------------------------------------------


class Link(repl.Badge):
    """repl.Badge with its own serial port and its records in memory. The
    port is opened again after every reset of the badge."""

    def __init__(self, device):
        super().__init__(None, None)
        self.device = device
        self.records = []
        self.fd = None
        self._path = None
        self._buf = b""
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def close(self):
        self._stop.set()
        self._thread.join(2)
        self._drop()

    def status(self):
        return {"connected": self.fd is not None, "path": self._path}

    def mark(self, label):
        with self._lock:
            self.records.append({"d": "ev", "s": "mark %s" % label})
            return len(self.records)

    def write(self, data, log=None):
        fd = self.fd
        if fd is None:
            raise OSError("not connected")
        view = memoryview(data)
        deadline = time.monotonic() + 5
        while view:
            try:
                view = view[os.write(fd, view):]
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.01)

    def _records(self, offset):
        with self._lock:
            return self.records[offset:]

    def _add(self, d, s, partial=None):
        record = {"d": d, "s": s, "t": time.time(), "m": time.monotonic()}
        if partial is not None:
            record["p"] = partial
        with self._lock:
            self.records.append(record)

    def _drop(self):
        fd, self.fd = self.fd, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
            self._add("ev", "close")

    def _open(self):
        found = sorted(glob.glob(self.device))
        if not found:
            return
        try:
            fd = os.open(found[0], os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except OSError:
            return
        try:
            tty.setraw(fd, termios.TCSANOW)
        except termios.error:
            pass
        self._path = found[0]
        self._buf = b""
        self.fd = fd
        self._add("ev", "open")

    def _read(self):
        while not self._stop.is_set():
            if self.fd is None:
                self._open()
                if self.fd is None:
                    time.sleep(0.2)
                    continue
            if not os.path.exists(self._path):
                self._drop()
                continue
            try:
                ready, _, _ = select.select([self.fd], [], [], 0.05)
                data = os.read(self.fd, 4096) if ready else None
            except (OSError, TypeError, ValueError):
                data = b""
            if data is None:
                if self._buf:  # a prompt has no newline
                    self._add("rx", self._buf.decode("utf-8", "replace"), partial=True)
                    self._buf = b""
                continue
            if not data:
                self._drop()
                continue
            self._buf += data
            while b"\n" in self._buf:
                line, _, self._buf = self._buf.partition(b"\n")
                self._add("rx", line.rstrip(b"\r").decode("utf-8", "replace"), partial=False)

    def lines_since(self, offset):
        return logparse.lines(self._records(offset))


# -- the pad script ----------------------------------------------------------

PAD = """
import sys, select, time, json, machine
import _zeniba as z, zeniba_shell
sh = zeniba_shell.Shell()
sh.boot()
m = machine.mem32
PINS = {'a': 7, 'b': 9, 'c': 10, 'u': 11, 'd': 6, 'h': 22}
def run(ms):
    end = time.ticks_add(time.ticks_ms(), ms)
    while time.ticks_diff(end, time.ticks_ms()) > 0:
        sh.step()
def press(pin):
    if sh.blanked:
        sh.wake('press')
    m[0xd0000020] = 1 << pin
    m[0xd0000038] = 1 << pin
    try:
        run(80)
    finally:
        m[0xd0000040] = 1 << pin
def app():
    if not (sh.runtime and z.occupant(0)):
        return None
    mods = z.modules(0)
    return getattr(mods.get('main'), 'APP', None) if mods else None
def state(n):
    s = {'n': n, 'mode': sh.mode, 'sel': sh.sel, 'items': [i.label for i in sh.items],
         'apps': [i.label for i in sh.items if i.pkg is not None and i.pkg.can('foreground')],
         'fg': z.phase(0) if sh.runtime and z.occupant(0) else 0,
         'wk': z.occupant(1) if sh.runtime else 0}
    a = app()
    if a is not None:
        try:
            s['ctl'] = {'screen': a.screen, 'kind': a.kind, 'sel': a.sel, 'seen': a.seen, 'doing': bool(a.doing),
                        'msg': a.msg, 'state': a.state(), 'data': a.data is not None, 'ended': a.ended,
                        'rows': [r[0] if type(r[0]) is str else 'end' for r in a.items()]}
        except Exception as e:
            s['ctl'] = {'error': type(e).__name__}
    print('PAD ' + json.dumps(s))
poll = select.poll()
poll.register(sys.stdin, select.POLLIN)
n = 0
state(n)
while True:
    sh.step()
    if not poll.poll(0):
        continue
    c = sys.stdin.read(1)
    n += 1
    if c in PINS:
        press(PINS[c])
        run(300)
    elif c == 'k':
        a = app()
        print('PADKEY ' + (a.data['key'] if a is not None and a.screen == 3 and a.data else ''))
    elif c == 'S':
        machine.soft_reset()
    elif c == 'R':
        machine.reset()
    state(n)
"""

# The screens of apps/ctf/main.py and the labels of the launcher.
HOME, JOIN, ASK, STOPPED = 0, 3, 4, 5
CONTROLS = "CTF Controls"
PROCESSES, SLEEP, DISK = "Processes", "Sleep", "USB disk mode"
BOOT_LINE = r"ZenibaOS"
# The boot line after the guard of docs/ctf-radio.md has cut the radio.
COVER_LINE = r"core 0 stopped or a core faulted with the access point up"
# Nothing answers at this address: a hard fault (as /fault of the H02 worker).
FAULT = "import machine; machine.mem32[0x30000000]\r"


class BadgeError(Exception):
    pass


def parse_pad(lines):
    """The last complete `PAD {...}` line, or None."""
    for line in reversed(lines):
        at = line.find("PAD {")
        if at >= 0:
            try:
                return json.loads(line[at + 4:])
            except ValueError:
                continue
    return None


class Console:
    """What both ways of pressing share: reboots over the console."""

    def __init__(self, link):
        self.link = link

    def interrupt(self):
        if not self.link.wait_connected(30):
            raise BadgeError("no serial port")
        if not self.link.interrupt(timeout=8):
            raise BadgeError("no REPL prompt after Ctrl-C")

    def fresh(self):
        """A fresh interpreter in the raw REPL. main.py does not run."""
        self.interrupt()
        if not self.link.raw_soft_reset():
            raise BadgeError("no raw prompt after the soft reset")

    def booted(self, since):
        """Waits for the next boot of the firmware's shell."""
        if not self.link.wait_disconnected(15):
            raise BadgeError("the badge did not reset")
        self.wait_boot(since)

    def wait_boot(self, since):
        if not self.link.wait_connected(60):
            raise BadgeError("the badge did not come back on serial")
        try:
            self.link.expect(BOOT_LINE, 40, since)
        except repl.ReplTimeout:
            pass  # the line can be lost; the scans that follow do not need it

    def restarted(self, since, timeout=60):
        """True once the serial port has gone away and come back."""
        deadline = time.monotonic() + timeout
        while True:
            events = [r["s"] for r in self.link._records(since) if r["d"] == "ev"]
            if "close" in events and "open" in events[events.index("close"):]:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.1)

    def fault(self):
        """At the prompt, after interrupt(): reads where nothing is."""
        self.link.write(FAULT.encode())

    def prompt_back(self, since):
        """The console's answer if the line returned, else None. A late
        prompt of the Ctrl-C comes before the echo of the line."""
        text = self.link.stream_since(since).rstrip()
        at = text.find("mem32[")
        if at >= 0 and "\n" in text[at:] and text.endswith(">>>"):
            return " ".join(text.splitlines()[-3:-1])[-160:]
        return None

    def restart(self):
        """A hard reset into the badge's own main.py."""
        self.interrupt()
        since = self.link.mark("restart")
        self.link.reset()
        self.booted(since)


class Pad(Console):
    """The buttons, driven from the laptop."""

    way = "buttons pulled low from the laptop"

    def __init__(self, link, clock=time.monotonic):
        super().__init__(link)
        self.clock = clock
        self.since = 0
        self.n = -1
        self.state = {}

    def boot(self):
        self.fresh()
        self.since = self.link.mark("pad")
        self.n = -1
        self.link.exec_nowait(PAD)
        self.wait_state(0, 60)

    def wait_state(self, n, timeout):
        deadline = self.clock() + timeout
        while True:
            lines = [x.text for x in self.link.lines_since(self.since)]
            s = parse_pad(lines)
            if s is not None and s["n"] >= n:
                self.n, self.state = s["n"], s
                return s
            if any(x.startswith("Traceback") or "\x04Traceback" in x for x in lines):
                time.sleep(0.5)
                raise BadgeError("the pad script raised: %s" % self.link.lines_since(self.since)[-1].text)
            if self.clock() >= deadline:
                raise BadgeError("no answer from the pad script in %d s" % timeout)
            time.sleep(0.05)

    def send(self, c):
        self.link.write(c.encode())
        return self.wait_state(self.n + 1, 30)

    def until(self, what, test, timeout=20):
        deadline = self.clock() + timeout
        s = self.send("s")
        while not test(s):
            if self.clock() >= deadline:
                ctl = s.get("ctl") or {}
                raise BadgeError("%s did not happen; the screen says %r, mode %s" % (what, ctl.get("msg"), s["mode"]))
            time.sleep(0.2)
            s = self.send("s")
        return s

    def controls(self, what, test, timeout=20):
        return self.until(what, lambda s: "rows" in (s.get("ctl") or {}) and test(s["ctl"]), timeout)

    # -- the launcher ------------------------------------------------------

    def launcher(self):
        s = self.send("s")
        for _ in range(4):
            if s["mode"] == "launcher":
                return s
            s = self.send("c" if s["mode"] == "procs" else "h")
        return self.until("the launcher", lambda s: s["mode"] == "launcher")

    def select(self, label):
        s = self.launcher()
        if label not in s["items"]:
            raise BadgeError("the launcher has no row %r" % label)
        for _ in range(len(s["items"]) + 2):
            if s["items"][s["sel"]] == label:
                return s
            s = self.send("d")
        raise BadgeError("could not select %r" % label)

    def open_controls(self):
        s = self.select(CONTROLS)
        if not s["wk"]:
            self.send("b")
            self.until("the CTF worker", lambda s: s["wk"])
            self.select(CONTROLS)
        self.send("a")
        return self.controls("CTF Controls", lambda c: c["screen"] == HOME and c["seen"]
                             and c["state"] in ("off", "on") and len(c["rows"]) > 0)

    # -- what the bench does -------------------------------------------------

    def start(self):
        """B on CTF Controls, A, Start game, UP. Returns at the join screen."""
        s = self.open_controls()
        if s["ctl"]["state"] == "on":
            raise BadgeError("a game is already on")
        s = self.controls("the row Start game", lambda c: "start" in c["rows"])
        for _ in range(len(s["ctl"]["rows"]) + 2):
            if s["ctl"]["rows"][s["ctl"]["sel"]] == "start":
                break
            s = self.send("d")
        self.controls("Start game selected", lambda c: c["screen"] == HOME and c["seen"]
                      and c["rows"][c["sel"]:c["sel"] + 1] == ["start"])
        self.send("a")
        self.controls("the start question", lambda c: c["screen"] == ASK and c["kind"] == "start" and c["data"]
                      and c["seen"])
        self.send("u")
        self.controls("the join screen", lambda c: c["screen"] == JOIN and c["data"] and not c["doing"], 40)

    def key(self):
        """The key of the join screen, as the app holds it to draw it."""
        since = self.link.mark("key")
        self.send("k")
        for line in self.link.lines_since(since):
            at = line.text.find("PADKEY ")
            if at >= 0:
                return line.text[at + 7:].strip()
        return ""

    def stop(self):
        """B, then A. Returns the time of the A; ended() reads the result."""
        s = self.send("s")
        if s["mode"] != "app" or "rows" not in (s.get("ctl") or {}):
            self.open_controls()
        self.send("b")
        self.controls("the stop question", lambda c: c["screen"] == ASK and c["kind"] == "stop" and c["seen"])
        at = self.clock()
        self.send("a")
        return at

    def ended(self):
        """What Controls says it saw of the end."""
        s = self.controls("the result of Stop", lambda c: c["screen"] == STOPPED and not c["doing"])
        return s["ctl"]["ended"]

    def home(self):
        self.launcher()

    def processes_stop(self):
        self.select(PROCESSES)
        self.send("a")
        self.until("the Processes screen", lambda s: s["mode"] == "procs")
        self.send("d")  # from FG to WK
        at = self.clock()
        self.send("b")
        self.until("the end of the worker", lambda s: not s["wk"])
        return at

    def other_app(self):
        """HOME, then another app. Returns its name, or None without one."""
        s = self.launcher()
        others = [x for x in s["apps"] if x != CONTROLS]
        if not others:
            return None
        name = "Citizen" if "Citizen" in others else others[0]
        self.select(name)
        self.send("a")
        self.until(name, lambda s: s["mode"] == "app" and s["fg"] == 2)
        return name

    def sleep(self):
        self.select(SLEEP)
        at = self.clock()
        self.send("a")
        self.until("the sleep screen", lambda s: s["mode"] == "sleep")
        return at

    def wake(self):
        if self.send("s")["mode"] != "sleep":
            raise BadgeError("the badge was not asleep any more")
        self.send("c")
        self.until("the wake", lambda s: s["mode"] != "sleep")

    def disk(self):
        self.select(DISK)
        at = self.clock()
        self.link.write(b"a")
        if not self.link.wait_disconnected(20):
            raise BadgeError("the badge did not reset into USB disk mode")
        return at

    def soft_reset(self):
        at = self.clock()
        self.link.write(b"S")
        return at

    def reset(self):
        """Returns at once; wait_boot() follows the scans."""
        at = self.clock()
        self.link.write(b"R")
        return at

    def stall(self):
        """Ctrl-C ends the pad script: core 0 makes no step any more."""
        at = self.clock()
        self.link.write(b"\x03")
        return at


class Hands(Console):
    """A person presses the buttons. The badge runs its own main.py."""

    way = "a person presses the buttons"

    def __init__(self, link, ask=input, ask_secret=None, out=print, clock=time.monotonic):
        super().__init__(link)
        self.ask, self.ask_secret, self.out, self.clock = ask, ask_secret, out, clock
        self.number = 0

    def say(self, text):
        self.number += 1
        self.out("")
        self.out("%d. %s" % (self.number, text))
        self.ask("   Press Enter when done. ")
        return self.clock()

    def boot(self):
        self.restart()

    def start(self):
        self.say("On the badge: B on CTF Controls, then A. Select Start game, A, then UP. Wait for the join screen.")

    def key(self):
        self.say("On the badge: press A twice, to the page that shows the key as text.")
        return self.ask_secret("   Type the key, without a space (it is not shown): ").replace(" ", "")

    def stop(self):
        return self.say("On the badge: B, then A (Stop CTF).")

    def ended(self):
        answer = self.ask("   Does the screen show all four parts as ended? y or n: ").strip().lower()
        ok = answer.startswith("y")
        return {"sessions": ok, "listeners": ok, "radio": ok}

    def home(self):
        self.say("On the badge: press HOME.")

    def processes_stop(self):
        return self.say("On the badge: HOME, open Processes, select WK, press B.")

    def other_app(self):
        self.say("On the badge: open Citizen or another app with A.")
        return "chosen by the person"

    def sleep(self):
        return self.say("On the badge: HOME, select Sleep, press A.")

    def wake(self):
        if not self.ask("   Is the screen still dark? y or n: ").strip().lower().startswith("y"):
            raise BadgeError("the badge was not asleep any more")
        self.say("On the badge: press C to wake it.")
        if not self.ask("   Is the launcher back? y or n: ").strip().lower().startswith("y"):
            raise BadgeError("the badge did not come back from Sleep")

    def disk(self):
        return self.say("On the badge: HOME, select USB disk mode, press A.")

    def soft_reset(self):
        """Ctrl-C and Ctrl-D, the second within the 20 s of the timer."""
        self.interrupt()
        at = self.clock()
        self.link.soft_reset()
        return at

    def reset(self):
        self.interrupt()
        at = self.clock()
        self.link.reset()
        return at

    def stall(self):
        at = self.clock()
        self.link.write(b"\r\x03\x03")
        return at


# -- identity, scores and the backup -------------------------------------------

IDENTITY = "import os, sys, json\nprint('ID ' + json.dumps([os.uname().version, sys.implementation._machine]))\n"

SCORES = """
import json
try:
    with open('/zeniba/ctf/s-%s.json', 'rb') as f:
        rec = json.loads(f.read()[8:])
    print('SCORES ' + json.dumps({n: a for n, a in rec[2] if n.startswith('bench-')}))
except OSError:
    print('SCORES {}')
"""

# Every file of both volumes. The public one is mounted at /system.
LISTING = """
import os, json, hashlib, binascii, vfs
mounted = [p for _, p in vfs.mount()]
for v in ('/', '/system'):
    if v not in mounted:
        raise OSError('the volume %s is not mounted' % v)
def walk(d):
    for e in os.ilistdir(d):
        p = d.rstrip('/') + '/' + e[0]
        if e[1] & 0x4000:
            if d != '/' or e[0] != 'system':
                walk(p)
        else:
            h = hashlib.sha256()
            with open(p, 'rb') as f:
                while True:
                    b = f.read(2048)
                    if not b:
                        break
                    h.update(b)
            print('BKF ' + json.dumps([p, binascii.hexlify(h.digest()).decode()]))
walk('/')
walk('/system')
print('BKF-END')
"""

READ = """
import binascii
with open(%r, 'rb') as f:
    while True:
        b = f.read(512)
        if not b:
            break
        print('BKD ' + binascii.b2a_base64(b).decode().strip())
print('BKD-END')
"""


def tagged(text, tag):
    """The JSON after `tag ` on the last line of text that has it."""
    for line in reversed(text.splitlines()):
        if line.startswith(tag + " "):
            return json.loads(line[len(tag) + 1:])
    raise BadgeError("no %s line from the badge" % tag)


def parse_listing(text):
    """{path on the badge: sha256}. ValueError for a listing cut short."""
    lines = text.splitlines()
    if "BKF-END" not in lines:
        raise ValueError("the file listing is not complete")
    return dict(json.loads(x[4:]) for x in lines if x.startswith("BKF "))


def parse_file(text):
    lines = text.splitlines()
    if "BKD-END" not in lines:
        raise ValueError("the file did not arrive whole")
    return b"".join(base64.b64decode(x[4:]) for x in lines if x.startswith("BKD "))


def local_path(folder, path):
    """Where the backup keeps a file of the badge."""
    parts = [p for p in path.split("/") if p]
    if not parts or ".." in parts or "." in parts:
        raise ValueError("unusable path %r" % path)
    volume = "public" if parts[0] == "system" else "private"
    return os.path.join(folder, volume, *(parts[1:] if volume == "public" else parts))


def volumes(paths):
    """(public, private) of some paths on the badge."""
    public = [p for p in paths if p.startswith("/system/")]
    return public, [p for p in paths if not p.startswith("/system/")]


def volume_totals(folder, listing):
    """{"public": (files, bytes), "private": ...} of a backup."""
    return {name: (len(paths), sum(os.path.getsize(local_path(folder, p)) for p in paths))
            for name, paths in zip(("public", "private"), volumes(listing))}


def backup(run, folder, serial, version):
    """Copies every file of both volumes and reads each copy back against the
    digest the badge computed. run(code) runs on the badge and returns its
    output. The manifest is written last."""
    listing = parse_listing(run(LISTING))
    public, private = volumes(listing)
    if not public or not private:
        raise BadgeError("nothing to copy from the %s volume" % ("public" if not public else "private"))
    os.makedirs(folder, mode=0o700)
    for path, digest in sorted(listing.items()):
        data = parse_file(run(READ % path))
        target = local_path(folder, path)
        os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
        with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(data)
        with open(target, "rb") as f:
            if hashlib.sha256(f.read()).hexdigest() != digest:
                raise BadgeError("the copy of %s does not match the badge" % path)
    manifest = {"serial": serial, "version": version, "files": listing}
    with os.fdopen(os.open(os.path.join(folder, "manifest.json"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                   "w") as f:
        json.dump(manifest, f, indent=1, sort_keys=True)
    return listing


def latest_backup(bench, serial):
    found = sorted(glob.glob(os.path.join(str(bench), "ctf-backup-%s-*" % serial, "manifest.json")))
    return os.path.dirname(found[-1]) if found else None


def verify_backup(folder, serial, listing):
    """None if the backup holds every file the badge has now, else why not.
    listing is parse_listing() of the badge."""
    if folder is None:
        return "there is no backup of this badge"
    with open(os.path.join(folder, "manifest.json")) as f:
        manifest = json.load(f)
    if manifest["serial"] != serial:
        return "the backup is of another badge"
    files = manifest["files"]
    for path, digest in files.items():
        try:
            with open(local_path(folder, path), "rb") as f:
                if hashlib.sha256(f.read()).hexdigest() != digest:
                    return "the backup copy of %s is damaged" % path
        except OSError:
            return "the backup copy of %s is missing" % path
    if not all(volumes(files)):
        return "the backup does not cover both volumes"
    changed = sorted(p for p in set(listing) | set(files) if listing.get(p) != files.get(p))
    if changed:
        return "the badge changed since the backup: %s" % ", ".join(changed[:5])
    return None

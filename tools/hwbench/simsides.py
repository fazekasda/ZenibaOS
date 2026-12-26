# SPDX-License-Identifier: Apache-2.0
"""The two sides of the badge and emulator comparison (task E21).

``Hardware`` is a badge on its USB port with a person at the buttons.
``Emulator`` is the program of ``nix run .#sim``, started and stopped here.
Both talk to the image through the same serial multiplexer and the same raw
REPL client, so that ``simrecord.py`` runs the same code on both. What differs is
only here: who presses a button, how files get onto the drive and how a
screen is looked at.

The emulator's side never opens a real serial port: it opens only the
pseudo-terminal that the emulator's relay made, and checks that. The badge's
side needs the serial number and refuses the emulator's.

Changes to the drive are lists of operations, the same for both sides:

    ("clear",)              remove everything
    ("tree", FOLDER, PATH)  copy a folder of the computer to PATH
    ("file", BYTES, PATH)   write a file
    ("remove", PATH)        remove a file or folder
    ("format",)             make a new FAT file system
"""

import hashlib
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

import cue
import devices
import repl
import serialmux

HERE = os.path.dirname(os.path.abspath(__file__))
SIM = os.path.join(os.path.dirname(HERE), "sim")
EMULATED_SERIAL = "eeeeeeeeeeee2350"
# The lines that end a boot: an ordinary one, one with C held, and disk mode.
BOOTED = r"ZenibaOS: Wi-Fi (join started|stays off)"
RECOVERY = r"ZenibaOS: recovery gesture \(C held\)"
DISK = r"ZenibaOS: USB disk mode\. The computer now owns"


class SideError(Exception):
    """The badge or the emulator did not do what the step needs."""


class Stopped(SideError):
    """It no longer answers."""


def tree(folder):
    """[(relative path, absolute path)] of the files of a folder, in the order
    in which they are copied. __pycache__ is left out."""
    out = []
    for base, folders, files in os.walk(folder):
        folders[:] = sorted(f for f in folders if f != "__pycache__")
        rel = os.path.relpath(base, folder)
        out += [(os.path.normpath(os.path.join(rel, f)).replace(os.sep, "/"), os.path.join(base, f))
                for f in sorted(files)]
    return out


class Side:
    """What both sides share: the multiplexer and the REPL client."""

    name = None
    serial = None  # its USB serial number
    boot_s = 60.0  # how long a restart may take, wall time

    def __init__(self, work, device):
        self.work = os.path.realpath(work)
        os.makedirs(self.work, mode=0o700, exist_ok=True)
        self.device = device
        self.log = os.path.join(self.work, "serial-%s.jsonl" % self.name)
        self._short = tempfile.mkdtemp(prefix="zcmp-")  # a Unix socket needs a short path
        self._mux = None
        self.badge = None

    # -- the port --

    def open(self):
        sock = os.path.join(self._short, "mux.sock")
        self._mux = serialmux.Mux(self.device, self.log, sock)
        self._thread = threading.Thread(target=self._mux.run, daemon=True)
        self._thread.start()
        self.badge = repl.Badge(sock, self.log)
        if not self.badge.wait_connected(self.boot_s):
            raise Stopped("no serial port")

    def close(self):
        if self._mux is not None:
            self._mux.stop()
            self._thread.join(5)
            self._mux = None
        shutil.rmtree(self._short, ignore_errors=True)

    def prompt(self):
        """Stops the shell and waits for the Python prompt. No soft reset."""
        if not self.badge.wait_connected(self.boot_s) or not self.badge.interrupt(timeout=20.0):
            raise Stopped("no Python prompt after Ctrl-C")

    def run(self, code, timeout=300.0):
        self.prompt()
        return self.badge.run(code, timeout)

    def wait_restart(self, line, since, timeout=None):
        """Waits until the port went away, came back and `line` was printed."""
        limit = timeout or self.boot_s
        if not self.badge.wait_closed(since, limit):
            raise Stopped("no restart in %d s" % limit)
        self.wait_line(line, since, limit)

    def wait_line(self, line, since, timeout=None):
        try:
            self.badge.wait_connected(timeout or self.boot_s)
            return self.badge.expect(line, timeout or self.boot_s, since)
        except repl.ReplTimeout:
            raise Stopped("no line like %r in %d s" % (line, timeout or self.boot_s)) from None

    def quiet(self, seconds=3.0):
        """Waits until nothing was printed for some seconds, so that the last
        lines of a boot are in the log. A worker that prints without end stops
        this wait after ten times as long."""
        end = time.monotonic() + 10 * seconds
        last, since = None, time.monotonic()
        while time.monotonic() < end:
            now = self.badge.status()["rx_bytes"]
            if now != last:
                last, since = now, time.monotonic()
            elif time.monotonic() - since >= seconds:
                return
            time.sleep(0.1)

    def restart(self):
        """machine.reset() at the prompt."""
        self.prompt()
        since = self.badge.mark("restart")
        self.badge.reset()
        self.wait_restart(BOOTED, since)
        self.quiet()

    def disk_mode(self):
        self.prompt()
        since = self.badge.mark("disk mode")
        self.badge.exec_nowait("import zeniba_disk\nzeniba_disk.request()")
        self.wait_restart(DISK, since)
        self.quiet(1.0)

    # -- what the sides do each in its way --

    def recover(self):
        """Brings a side back that stopped answering."""
        raise NotImplementedError

    def release(self):
        """Lets go of what a stopped step may still hold."""

    def ended(self):
        """Why the side itself is gone, or None. Only the emulator can know."""
        return None

    def hold_c(self):
        raise NotImplementedError

    def walk(self, presses, shots):
        """Presses the buttons. `presses` are (button, what the screen then
        shows). `shots(n)` gives the file for the picture after press n. Returns
        the person's answer for each press, or None."""
        raise NotImplementedError

    def look(self, text, shot):
        """A screen to judge. Returns [the person's answer], or None."""
        raise NotImplementedError

    def edit(self, operations):
        """In disk mode: changes the drive, and starts the badge again."""
        raise NotImplementedError

    def cut_copy(self, data, path):
        """In disk mode: a copy that is cut in the middle. What is left of it
        stays. Returns what is known about the cut. The badge stays in disk
        mode."""
        raise NotImplementedError

    def no_battery(self):
        """Before the first power cut."""

    def cut_power(self, number, total):
        """Ends the power, or what stands for it, while the badge saves."""
        raise NotImplementedError


# ---- the badge -------------------------------------------------------------


class Person:
    """The operator at the terminal, and the sound."""

    REPEAT = 2.0

    def __init__(self, ask=input, say=print, sound=True):
        self._ask, self.say = ask, say
        self._player = cue.player() if sound else None
        self._wav = None
        if self._player:
            handle, self._wav = tempfile.mkstemp(suffix=".wav")
            os.close(handle)
            cue.write_wav(self._wav, cue.SOUNDS["a"])

    def close(self):
        if self._wav:
            os.unlink(self._wav)
            self._wav = None

    def word(self, text, *words):
        """Asks until one of the words is typed."""
        while True:
            got = self._ask("%s [%s] " % (text, "/".join(words))).strip().lower()
            if got in words:
                return got

    def text(self, question):
        """Asks until something is typed."""
        while True:
            got = self._ask(question + " ").strip()
            if got:
                return got

    def numbers(self, question, highest):
        while True:
            got = self.text(question).replace(",", " ").split()
            if got and all(x.isdecimal() and 1 <= int(x) <= highest for x in got):
                return sorted({int(x) for x in got})

    def beep(self):
        if self._wav:
            subprocess.Popen([self._player, self._wav], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def timed(self, text, done, limit=120.0):
        """Shows the step, waits for "ready", then plays the sound again and
        again until done() is true. False after `limit` seconds."""
        self.say(text)
        self.word("Type ready. Act when you hear the sound.", "ready")
        self.say(">>> NOW")
        end, next_beep = time.monotonic() + limit, 0.0
        while not done():
            now = time.monotonic()
            if now >= end:
                return False
            if now >= next_beep:
                self.beep()
                next_beep = now + self.REPEAT
            time.sleep(0.1)
        self.say("    registered")
        return True


class Hardware(Side):
    name = "badge"

    def __init__(self, work, serial, person=None):
        if not re.fullmatch(r"[0-9a-fA-F]{16}", serial) or serial.lower() == EMULATED_SERIAL:
            raise SideError("%s is not the serial number of a badge" % serial)
        super().__init__(work, devices.serial_glob(serial))
        self.serial = serial
        self.person = person or Person()
        self._mounted = None

    def close(self):
        self.release()
        super().close()
        self.person.close()

    def recover(self):
        since = self.badge.mark("recover")
        if not self.person.timed("The badge does not answer. Press the button labelled RESET once.",
                                 lambda: self.badge.find_since(since, [BOOTED])[0]):
            raise Stopped("the badge did not come back after RESET")
        self.quiet()

    def hold_c(self):
        since = self.badge.mark("hold C")
        if not self.person.timed(
                "Hold the button labelled C. While you hold it, press and release RESET. Keep C held until the"
                " recovery screen shows, then let go.", lambda: self.badge.find_since(since, [RECOVERY])[0]):
            raise SideError("the badge did not report C held at reset")
        self.quiet()

    def walk(self, presses, shots):
        self.person.say("Press these buttons, one after the other. Compare each screen before the next press:")
        for n, (button, text) in enumerate(presses, 1):
            self.person.say("  %2d. %-5s -> %s" % (n, button.upper(), text))
        self.person.word("Type done after the last press.", "done")
        self.quiet(1.0)
        answers = ["same"] * len(presses)
        if self.person.word("Were all these screens as on the sheet?", "y", "n") == "n":
            wrong = self.person.numbers("The numbers of the screens that differ, for example 2 5:", len(presses))
            for n in wrong:
                answers[n - 1] = self._reason("Screen %d: what differs?" % n)
        return answers

    def look(self, text, shot):
        self.person.say("Look at the badge: " + text)
        if self.person.word("Is the screen as on the sheet?", "y", "n") == "y":
            return ["same"]
        return [self._reason("What differs?")]

    def _reason(self, question):
        return "not the same: " + self.person.text(question)

    # -- the drive, through udisks --

    def _volume(self, timeout=60.0):
        found = devices.wait_for(lambda: devices.find_volume(devices.lsblk(), serial=self.serial), timeout)
        if found is None:
            raise SideError("the badge's drive did not appear")
        return found["path"]

    def _same(self, path):
        """Looks at the device again, directly before something is done to it.
        After a drop the kernel can give the name /dev/sdX to another disk.
        find_volume wants USB and this badge's serial number."""
        found = devices.find_volume(devices.lsblk(), serial=self.serial)
        if found is None or found["path"] != path:
            raise SideError("%s is no longer the badge's drive. Nothing was done to it" % path)
        return path

    def _mount(self, path):
        self._mounted = path
        return devices.mount(self._same(path))

    def _unmount(self, path):
        devices.unmount(self._same(path))
        self._mounted = None

    def release(self):
        """After a stop: leaves the drive unmounted, if it is still there."""
        if self._mounted is None:
            return
        try:
            self._unmount(self._mounted)
        except Exception as e:  # noqa: BLE001 the first error is the one to report
            self.person.say("The drive could not be unmounted: %s. Eject it in the file manager." % e)

    def edit(self, operations):
        path = self._volume()
        for operation in operations:
            if operation[0] == "format":
                self._unmount(path)
                self._same(path)
                subprocess.run(["gdbus", "call", "--system", "--dest", "org.freedesktop.UDisks2", "--object-path",
                                "/org/freedesktop/UDisks2/block_devices/" + os.path.basename(path), "--method",
                                "org.freedesktop.UDisks2.Block.Format", "vfat", "{}"], check=True, capture_output=True)
                path = self._volume()
            else:
                self._apply(self._mount(path), operation)
        since = self.badge.mark("eject")
        self._unmount(path)
        devices.eject(self._same(path))
        self.wait_restart(BOOTED, since)
        self.quiet()

    @staticmethod
    def _apply(root, operation):
        kind = operation[0]
        if kind == "clear":
            for name in os.listdir(root):
                Hardware._remove(os.path.join(root, name))
        elif kind == "tree":
            for rel, source in tree(operation[1]):
                devices.copy_file(source, os.path.join(root, operation[2], rel))
        elif kind == "file":
            target = os.path.join(root, operation[2])
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as f:
                f.write(operation[1])
                f.flush()
                os.fsync(f.fileno())
        elif kind == "remove":
            Hardware._remove(os.path.join(root, operation[1]))
        else:
            raise ValueError(kind)

    @staticmethod
    def _remove(path):
        if os.path.isdir(path):
            shutil.rmtree(path)
        elif os.path.lexists(path):
            os.unlink(path)

    def cut_copy(self, data, path):
        volume = self._volume()
        target = os.path.join(self._mount(volume), path)
        since = self.badge.mark("cut copy")
        written, failed = [0], []

        def copy():
            try:
                with open(target, "wb") as f:
                    for at in range(0, len(data), 65536):
                        f.write(data[at:at + 65536])
                        f.flush()
                        os.fsync(f.fileno())
                        written[0] = at + 65536
            except OSError as e:
                failed.append(e.strerror)

        thread = threading.Thread(target=copy, daemon=True)

        def pulled():
            if thread.ident is None:
                thread.start()
            return not self.badge.connected()

        if not self.person.timed("A copy to the badge starts with the sound. Pull the USB cable out of the badge while"
                                 " it runs: you have about 10 seconds. The battery stays in.", pulled, 60.0):
            raise SideError("the cable was not pulled")
        thread.join(60)
        if not failed:
            raise SideError("the copy was complete before the cable was pulled")
        if not self.person.timed("Plug the cable in again.", self.badge.connected):
            raise SideError("the cable did not come back")
        self._mounted = None  # the pull took the mount away
        self._volume()
        restarted = bool(self.badge.find_since(since, [r"^ZenibaOS: "])[0])
        return {"restarted by the pull": restarted, "bytes before the pull": written[0]}

    def no_battery(self):
        self.person.word("Disconnect the battery. The USB cable stays in, and the badge goes on. Type ready when it is"
                         " out.", "ready")

    def cut_power(self, number, total):
        if not self.person.timed(
                "Cut %d of %d. The screen says PULL USB NOW. The battery must be out. Pull the USB cable."
                % (number, total), lambda: not self.badge.connected()):
            raise SideError("the cable was not pulled")
        since = self.badge.mark("power back")
        if not self.person.timed("Plug the cable in again.", lambda: self.badge.find_since(since, [BOOTED])[0]):
            raise Stopped("the badge did not start after the power cut")
        self.quiet()


# ---- the emulator ----------------------------------------------------------


class Emulator(Side):
    """The emulated badge. `program` is the program of the package sim-run."""

    name = "emulator"
    serial = EMULATED_SERIAL
    boot_s = 300.0

    def __init__(self, work, program, uf2, apps):
        self.state = os.path.join(os.path.realpath(work), "sim")
        super().__init__(work, self.state + ".usb")
        self.program, self.uf2, self.apps = program, os.path.realpath(uf2), apps
        self.process = None
        self.fifo = os.path.join(self._short, "buttons")
        os.mkfifo(self.fifo, 0o600)
        # badgesim.py starts this in place of its window.
        self.panel = os.path.join(self._short, "panel")
        with open(self.panel, "w") as f:
            f.write('#!/bin/sh\nexec "%s" -B "%s" "$@"\n' % (sys.executable, os.path.join(SIM, "panelbuttons.py")))
        os.chmod(self.panel, 0o700)
        self.console = os.path.join(self.work, "sim-console.log")

    def open(self, fresh=True):
        self._start(fresh)
        super().open()
        self.wait_line(BOOTED, 0)
        self.quiet()

    def close(self):
        try:
            self._stop()
        finally:
            super().close()

    def _start(self, fresh=False):
        if os.path.lexists(self.device):
            raise SideError("%s is there already: is another emulator running on this folder?" % self.device)
        env = dict(os.environ, PANEL_BUTTONS=self.fifo, DISPLAY=":none", PYTHONDONTWRITEBYTECODE="1")
        with open(self.console, "ab") as log:
            begin = log.tell()
            self.process = subprocess.Popen(
                [self.program, "--image", self.uf2, "--apps", self.apps, "--state", self.state, "--window-python",
                 self.panel] + (["--fresh"] if fresh else []),
                env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        end = time.monotonic() + self.boot_s
        while True:
            with open(self.console, "rb") as f:
                f.seek(begin)
                made = re.findall(rb"usbserial: the port is (/dev/pts/\d+)", f.read())
            # Only the terminal that the relay says it made.
            if made and os.path.realpath(self.device) == made[-1].decode():
                return
            if self.process.poll() is not None:
                raise Stopped("the emulator ended with code %d, see %s" % (self.process.returncode, self.console))
            if time.monotonic() > end:
                raise Stopped("the emulator has no serial port after %d s" % self.boot_s)
            time.sleep(0.1)

    def _stop(self):
        """Ends the emulator, which saves the flash file."""
        if self.process is None:
            return
        process, self.process = self.process, None
        if process.poll() is None:
            process.send_signal(signal.SIGINT)
            try:
                process.wait(60)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                raise Stopped("the emulator did not end") from None
        if process.returncode:
            raise Stopped("the emulator ended with code %d, see %s" % (process.returncode, self.console))

    def ended(self):
        if self.process is None or self.process.poll() is None:
            return None
        with open(self.console, "rb") as f:
            f.seek(max(0, os.path.getsize(self.console) - 20000))
            halted = re.findall(r'msg="(core\d halted)" reason="([^"]*)"', f.read().decode("utf-8", "replace"))
        return "the emulator ended with code %d" % self.process.returncode + (
            ": %s, %s" % halted[-1] if halted else "")

    def recover(self):
        try:
            self._stop()
        except Stopped:
            pass  # that is why we are here
        since = self.badge.mark("recover")
        self._start()
        self.wait_line(BOOTED, since)
        self.quiet()

    # -- buttons and pictures --

    def _button(self, *lines):
        fd = os.open(self.fifo, os.O_WRONLY | os.O_NONBLOCK)
        try:
            os.write(fd, "".join(line + "\n" for line in lines).encode())
        finally:
            os.close(fd)

    def hold_c(self):
        since = self.badge.mark("hold C")
        self._button("press c", "press reset", "release reset")
        try:
            self.wait_restart(RECOVERY, since)
        finally:
            self._button("release c")
        self.quiet()

    def _picture(self):
        """The bytes of screen.png, or None. The emulator can write that folder,
        so nothing but a plain file is read."""
        try:
            fd = os.open(os.path.join(self.state, "screen.png"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return None
        with os.fdopen(fd, "rb") as f:
            return f.read(1 << 20)

    def _settled(self, before=None):
        """The picture once it is no longer `before` and stayed the same for
        2.5 s. A moving screen is taken after 12 s."""
        start = time.monotonic()
        last, since = None, start
        while True:
            now, picture = time.monotonic(), self._picture()
            if picture != last:
                last, since = picture, now
            if picture is None or picture == before:
                if now - start > 40:
                    raise SideError("the button changed nothing on the screen")
            elif now - since >= 2.5 or now - start > 12:
                return picture
            time.sleep(0.1)

    def walk(self, presses, shots):
        for n, (button, _) in enumerate(presses, 1):
            before = self._settled()
            self._button("press " + button, "release " + button)
            with open(shots(n), "wb") as f:
                f.write(self._settled(before))
        self.quiet(1.0)

    def look(self, text, shot):
        with open(shot, "wb") as f:
            f.write(self._settled())

    # -- the drive, as a file while the emulator is off --

    def edit(self, operations):
        """The pseudo-terminal has no drive. So the emulator ends in disk mode,
        the operations are made on the public partition of its flash file, and
        it starts again. The computer's FAT code is mtools and mkfs.fat."""
        sys.path.insert(0, SIM)
        import mkflash

        self._stop()
        _, defs = mkflash.read_layout(mkflash.DEFAULT_LAYOUT)
        lo = defs["ZF_PUBLIC_OFFSET"]
        hi = lo + defs["ZF_PUBLIC_BYTES"]
        flash = os.path.join(self.state, "flash.bin")
        with os.fdopen(os.open(flash, os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
            data = bytearray(f.read())
        if len(data) != defs["ZF_FLASH_BYTES"]:
            raise SideError("the flash file has %d bytes" % len(data))
        with tempfile.TemporaryDirectory(dir=self._short) as folder:
            volume = os.path.join(folder, "public.fat")
            with open(volume, "wb") as f:
                f.write(data[lo:hi])
            for operation in operations:
                self._apply(volume, operation, folder)
            with open(volume, "rb") as f:
                new = f.read()
        if len(new) != hi - lo:
            raise SideError("the drive came out as %d bytes" % len(new))
        data[lo:hi] = new
        mkflash.write_atomic(flash, bytes(data))
        since = self.badge.mark("eject")
        self._start()
        self.wait_line(BOOTED, since)
        self.quiet()

    @staticmethod
    def _mtools(volume, *command):
        env = {"PATH": os.environ["PATH"], "HOME": os.path.dirname(volume), "LC_ALL": "C.UTF-8", "TZ": "UTC",
               "MTOOLS_SKIP_CHECK": "1"}
        command = [command[0]] + (["-i", volume] if command[0] != "mkfs.fat" else []) + list(command[1:])
        p = subprocess.run(command, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           start_new_session=True)
        if p.returncode:
            raise SideError("%s failed: %s" % (command[0], (p.stderr + p.stdout).strip()))
        return p.stdout

    @classmethod
    def _entries(cls, volume, folder=""):
        out = cls._mtools(volume, "mdir", "-b", "-a", "::" + folder)
        return [x.strip().removeprefix("::").strip("/") for x in out.splitlines() if x.strip()]

    @classmethod
    def _folders(cls, volume, path):
        """Makes the folders above path."""
        parts = path.split("/")[:-1]
        for i in range(len(parts)):
            if "/".join(parts[:i + 1]) not in cls._entries(volume, "/".join(parts[:i])):
                cls._mtools(volume, "mmd", "::" + "/".join(parts[:i + 1]))

    @classmethod
    def _apply(cls, volume, operation, folder):
        kind = operation[0]
        if kind == "clear":
            for name in cls._entries(volume):
                cls._mtools(volume, "mdeltree", "::" + name)
        elif kind == "format":
            cls._mtools(volume, "mkfs.fat", "-S", "4096", volume)
        elif kind == "tree":
            for rel, source in tree(operation[1]):
                cls._folders(volume, operation[2] + "/" + rel)
                cls._mtools(volume, "mcopy", "-o", source, "::" + operation[2] + "/" + rel)
        elif kind == "file":
            source = os.path.join(folder, "new")
            with open(source, "wb") as f:
                f.write(operation[1])
            cls._folders(volume, operation[2])
            cls._mtools(volume, "mcopy", "-o", source, "::" + operation[2])
        elif kind == "remove":
            if operation[1] in cls._entries(volume, os.path.dirname(operation[1])):
                cls._mtools(volume, "mdeltree", "::" + operation[1])
        else:
            raise ValueError(kind)

    def cut_copy(self, data, path):
        """No cable and no copy here, so nothing is cut. The step's report says
        so."""
        return {"restarted by the pull": None, "bytes before the pull": None}

    def cut_power(self, number, total):
        """The RESET button stands for the cut. It ends the save between two
        flash operations, never inside one."""
        time.sleep(1.0 + 0.37 * number)
        since = self.badge.mark("cut %d" % number)  # a restart before the cut must not count
        self._button("press reset", "release reset")
        self.wait_restart(BOOTED, since)
        self.quiet()


def sha256(data):
    return hashlib.sha256(data).hexdigest()

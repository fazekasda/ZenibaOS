#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""An emulated badge to work with (emulator task E06). See README.md.

  nix run .#sim -- [--image NAME|FILE.uf2] [--apps DIR] [--state DIR] [--fresh] [--no-window] [--usbip [PORT]]

The state folder holds the badge:

  flash.bin    its flash, saved at Ctrl-C and on a badge reset
  screen.png   the current screen
  console.log  what the last run printed
  state.json   the image and the apps the flash file was made with

Beside it, while the badge runs, STATE.usb is the badge's USB serial port, a
link to a pseudo-terminal (usbserial.py). With --usbip there is no such link:
the whole USB device is offered over USB/IP (usbip.py). With a display, a
window shows the screen and takes the keys (window.py).

The emulator is third-party code and runs in the sandbox of smoke.py: no
network, /nix/store read-only and the state folder. So it can write anything
to that folder. Nothing here follows a link in it, and only plain files are
read back.
"""

import argparse
import codecs
import contextlib
import fcntl
import hashlib
import json
import os
import queue
import selectors
import shlex
import signal
import socket
import stat
import subprocess
import sys
import threading
import time

import mkflash
import smoke
import usbip
import usbserial
import window

PROGRAM = "sim"
# The image NAME is the package tufty2350-NAME with zenibaos-NAME.uf2.
IMAGES = ("v1-candidate", "netnative", "ctf")
# Left by a write that was killed: the emulator's and mkflash's temporaries.
LEFTOVERS = (".flash.bin-", ".screen.png-", ".mkflash-")
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
# How long the emulator may take to save and end before it is killed.
STOP_SECONDS = 30
# The emulator only takes a cycle budget: about 30 years of badge time.
FOREVER = "1000000000"
# What state.json of ours holds. Without it a folder with things in it is not
# written to.
MARKER = "zenibaos-sim"
# Console output kept for a terminal that does not read. console.log has all.
PENDING_BYTES = 4 << 20
# 7 is the emulator's code for a flash file that it could not save (patch 0009).
EXITS = dict(smoke.EXITS)
EXITS[7] = "the flash file could not be saved: what the badge saved since its last reset is lost"
# Patch 0015: usbip.py sent the emulator something it does not take.
EXITS[8] = "the USB/IP server broke the protocol of the USB socket"


class SimError(Exception):
    pass


# ---- the terminal ----

def write_out(stream, data):
    """Writes bytes to a standard stream without Python's buffer, so that a
    closed pipe leaves nothing to fail on at exit."""
    try:
        fd = stream.fileno()
    except (AttributeError, OSError, ValueError):  # a test's stream
        if hasattr(stream, "buffer"):
            stream.buffer.write(data)
        else:
            stream.write(data.decode(errors="replace"))
        return
    while data:
        data = data[os.write(fd, data):]


def say(text, stream=None):
    with contextlib.suppress(OSError):
        write_out(stream or sys.stdout, (text + "\n").encode(errors="replace"))


def printable(text):
    """Without control characters, which could command the terminal."""
    return "".join(c for c in text if c.isprintable() or c in "\n\r\t")


class Terminal:
    """A standard stream written by a thread of its own, so that a reader that
    stops, such as a pager, never stops this program. On a terminal only text
    goes through."""

    def __init__(self, stream):
        self.stream = stream
        try:
            tty = os.isatty(stream.fileno())
        except (AttributeError, OSError, ValueError):
            tty = False
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace") if tty else None
        self.pending = queue.Queue()
        self.size = 0  # not exact under threads; only a limit on memory
        self.thread = threading.Thread(target=self._copy, daemon=True)
        self.thread.start()

    def write(self, data):
        if self.decoder:
            data = printable(self.decoder.decode(data)).encode()
        if data and self.size < PENDING_BYTES:
            self.size += len(data)
            self.pending.put(data)

    def flush(self):
        pass

    def say(self, text):
        self.write((text + "\n").encode(errors="replace"))

    def _copy(self):
        broken = False
        while (data := self.pending.get()) is not None:
            self.size -= len(data)
            if not broken:
                try:
                    write_out(self.stream, data)
                except OSError:
                    broken = True

    def close(self, stopping):
        """Waits until all is written, but only a second once stopping() is
        true: then nobody may be reading."""
        self.pending.put(None)
        deadline = None
        while self.thread.is_alive():
            self.thread.join(0.1)
            if stopping():
                deadline = deadline or time.monotonic() + 1
                if time.monotonic() > deadline:
                    return


# ---- the state folder ----

def default_state(image, env):
    base = env.get("XDG_STATE_HOME", "")
    if not os.path.isabs(base):  # unset, or not allowed by the XDG rules
        base = os.path.join(env.get("HOME") or os.path.expanduser("~"), ".local", "state")
    name = image if image in IMAGES else "uf2-" + os.path.basename(image).removesuffix(".uf2")
    return os.path.join(base, "zenibaos-sim", name)


def open_state(wanted):
    """Returns the real path of the state folder and a descriptor that holds
    its lock. The folder must be new, empty or a state folder, because the
    emulator can write all of it."""
    folder = smoke.keep_folder(wanted, who=PROGRAM, what="the state folder")
    # The lock is on the folder itself, which the emulator cannot replace.
    lock = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SimError("%s is in use by another run" % folder) from None
        # Leftovers of a killed write of ours may be all that a first run left.
        others = any(not name.startswith(LEFTOVERS) for name in os.listdir(folder))
        if others and (read_record(folder) or {}).get(MARKER) != 1:
            raise SimError("%s is not a state folder of this command: it is not empty, and it has no state.json"
                           " that this command wrote. Nothing in it was changed. Give an empty or new folder, or, if it"
                           " is a damaged state folder, remove it first; that discards the badge's data." % folder)
    except BaseException:
        os.close(lock)
        raise
    return folder, lock


def read_plain(path, limit):
    """The bytes of the plain file at path, or None if nothing is there. A link,
    a pipe or a folder is refused."""
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise SimError("%s: %s. Only a plain file is read; remove it." % (path, e.strerror)) from None
    try:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            raise SimError("%s is not a plain file; remove it" % path)
        with os.fdopen(handle, "rb", closefd=False) as f:
            data = f.read(limit + 1)
    finally:
        os.close(handle)
    if len(data) > limit:
        raise SimError("%s is too large" % path)
    return data


def read_record(folder):
    """What state.json says, or None if there is none."""
    data = read_plain(os.path.join(folder, "state.json"), 65536)
    if data is None:
        return None
    try:
        record = json.loads(data)
    except (ValueError, RecursionError):
        record = None
    return record if isinstance(record, dict) else {}


def write_record(folder, record):
    mkflash.write_atomic(os.path.join(folder, "state.json"), (json.dumps(record, indent=1) + "\n").encode())


def remove(path):
    """Removes the file or link at path, if there is one."""
    with contextlib.suppress(FileNotFoundError):
        os.remove(path)


# ---- what goes into the flash file ----

def sha256(data):
    return hashlib.sha256(data).hexdigest()


def apps_digest(folder):
    """A hash of what mkflash would copy from the apps folder."""
    if not os.path.isdir(folder):
        raise SimError("%s: not a folder" % folder)
    h = hashlib.sha256()
    for target, folders, files in mkflash._walk(os.path.abspath(folder), ""):
        h.update(json.dumps([target, folders, [os.path.basename(f) for f in files]]).encode())
        for path in files:
            with open(path, "rb") as f:
                h.update(sha256(f.read()).encode())
    return h.hexdigest()


def nix_build(flake, package):
    """Builds one package of this repository's flake and returns its path."""
    command = ["nix", "--extra-experimental-features", "nix-command flakes", "build", "--no-link",
               "--print-out-paths", "--no-write-lock-file", "path:%s#%s" % (flake, package)]
    say("%s: building %s (a first build takes long)" % (PROGRAM, package))
    try:
        p = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
    except FileNotFoundError:
        raise SimError("nix is not on PATH") from None
    if p.returncode:
        raise SimError("nix could not build %s" % package)
    return p.stdout.strip()


def find_uf2(image, flake):
    if image in IMAGES:
        return os.path.join(nix_build(flake, "tufty2350-" + image), "zenibaos-%s.uf2" % image)
    if not os.path.isfile(image):
        raise SimError("--image %s: not a file, and not one of %s" % (image, ", ".join(IMAGES)))
    return image


def prepare(folder, uf2, apps, apps_given, fresh, layout):
    """Makes or updates folder/flash.bin. `apps` is the folder for a new public
    volume; `apps_given` says whether the user named it."""
    flash = os.path.join(folder, "flash.bin")
    parts, defs = mkflash.read_layout(layout)
    with open(uf2, "rb") as f:
        firmware = sha256(f.read())
    # What is true before there is a flash file.
    unknown = {MARKER: 1, "layout": [list(p) for p in parts]}
    new = dict(unknown, firmware=firmware, apps=apps_digest(apps))
    record = read_record(folder)
    if record is None and not os.path.lexists(flash):
        # First of all: with it a folder that holds only part of a state is
        # still a state folder.
        write_record(folder, unknown)
    record = record or {}
    old = None if fresh else read_plain(flash, defs["ZF_FLASH_BYTES"])
    if old is None:
        # Built beside the old file, which stays if this fails.
        built = os.path.join(folder, ".mkflash-new")
        try:
            mkflash.build(uf2, built, apps=apps, layout=layout)
            # The old file goes before the record changes, so that the record
            # never describes another file than the one in place. A run that is
            # interrupted here leaves no file, and the next one builds it.
            remove(flash)
            write_record(folder, new)
            os.replace(built, flash)
        finally:
            remove(built)
        say("%s: made a new flash file" % PROGRAM)
        return
    if len(old) != defs["ZF_FLASH_BYTES"] or record.get("layout") != new["layout"]:
        raise SimError("%s does not fit this flash layout, or state.json does not say what it was made with. --fresh"
                       " makes a new one and discards the badge's data." % flash)
    if record.get("apps") != new["apps"]:
        if apps_given:
            raise SimError("the state was made with other apps than those in %s. The public volume is not replaced."
                           " --fresh makes a new flash file with these apps and discards the badge's data." % apps)
        say("%s: the state holds other apps than the default ones; --fresh takes the default ones and discards"
            " the badge's data" % PROGRAM)
    new.pop("apps")
    if "apps" in record:
        new["apps"] = record["apps"]
    if record.get("firmware") != firmware:
        data = mkflash.replace_firmware(uf2, old, layout=layout)
        # No record may name the old image for the new file.
        write_record(folder, {k: v for k, v in new.items() if k != "firmware"})
        mkflash.write_atomic(flash, data)
        write_record(folder, new)
        say("%s: the image changed: wrote the new firmware into the flash file and kept both volumes" % PROGRAM)
    else:
        say("%s: kept the flash file" % PROGRAM)


# ---- the emulator ----

def command(a, folder):
    """The emulator and its arguments."""
    return [a.emulator, "-boards", a.board, "-board", "tufty", "-flash", os.path.join(folder, "flash.bin"),
            "-seconds", FOREVER, "-hang-cycles", "0", "-realtime", "-stop-on-signal",
            "-lcd-png", os.path.join(folder, "screen.png"), "-lcd-png-every", "1s", "-log-format", "text"]


class Emulator:
    """The running emulator, in bubblewrap if `bwrap` is given. Tests run it
    without. `extra` arguments and the descriptors `pass_fds` go to the
    emulator."""

    def __init__(self, arguments, folder, bwrap=None, extra=(), pass_fds=()):
        prefix, info, write = [], None, None
        if bwrap:
            info, write = os.pipe()
            # The emulator is process 1 of the sandbox, and bubblewrap tells
            # its number, so that signals can be sent to it.
            prefix = smoke.sandbox(bwrap, folder) + ["--as-pid-1", "--info-fd", str(write)]
            pass_fds = tuple(pass_fds) + (write,)
        try:
            # A session of its own: Ctrl-C at the terminal must reach only this
            # program. Otherwise bubblewrap dies and takes the emulator with it
            # before the flash file is saved. No stdin: through an inherited one
            # the emulator could use the terminal.
            self.process = subprocess.Popen(prefix + list(arguments) + list(extra), stdin=subprocess.DEVNULL,
                                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, pass_fds=pass_fds,
                                            start_new_session=True)
        finally:
            if write is not None:
                os.close(write)
        self.pid = self.process.pid
        self.output = self.process.stdout
        if info is not None:
            data = b""
            with os.fdopen(info, "rb") as f:
                while b"}" not in data:
                    chunk = f.read1(4096)
                    if not chunk:
                        break  # bubblewrap failed; its message is in the output
                    data += chunk
            if b"}" in data:
                self.pid = json.loads(data)["child-pid"]

    def stop(self):
        """Asks the emulator to save and end."""
        if self.process.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(self.pid, signal.SIGINT)

    def kill(self):
        self.process.kill()  # --die-with-parent ends what is in the sandbox


def serve(emulator, sinks, stopping, selector=None, report=say):
    """Copies the emulator's output to `sinks` until it ends, and stops it when
    stopping() is true. Returns its exit code. `selector` may hold more
    descriptors, each with a function to call as its data."""
    selector = selector or selectors.DefaultSelector()
    selector.register(emulator.output, selectors.EVENT_READ, None)
    sinks = list(sinks)
    deadline = None
    while True:
        if stopping():
            if deadline is None:
                deadline = time.monotonic() + STOP_SECONDS
            if time.monotonic() > deadline:
                report("%s: the emulator did not end; killing it" % PROGRAM)
                emulator.kill()
                deadline = float("inf")
            elif deadline != float("inf"):
                # Again each round: a signal that came before the emulator
                # listened for it is lost.
                emulator.stop()
        for key, _ in selector.select(0.5):
            if key.data is not None:
                key.data()
                continue
            data = os.read(key.fd, 65536)
            if not data:
                selector.unregister(emulator.output)
                return emulator.process.wait()
            for sink in list(sinks):
                try:
                    sink.write(data)
                    sink.flush()
                except OSError:
                    sinks.remove(sink)  # a closed pipe or a full disk must not end the badge


class Window:
    """window.py as a process of its own, on the host side of a socket whose
    other end the emulator gets. Nothing that happens to it ends the badge,
    except that a person closes it."""

    WAIT = 5  # seconds it has to end by itself

    def __init__(self, a, report):
        self.report = report
        self.process = None
        self.args, self.pass_fds, self._host, self._child = [], (), None, None
        if not a.window:
            return
        self._host, self._child = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        self.args = ["-panel-fd", str(self._child.fileno())]
        self.pass_fds = (self._child.fileno(),)
        self.command = [a.window, os.path.join(os.path.dirname(os.path.abspath(__file__)), "window.py"),
                        "--fd", str(self._host.fileno()), "--title",
                        "ZenibaOS sim - %s" % os.path.basename(a.image)]

    def started(self):
        """Call once the emulator has its end of the socket."""
        if self._host is None:
            return
        try:
            # A session of its own, like the emulator: Ctrl-C ends the badge,
            # and the window follows it.
            self.process = subprocess.Popen(self.command, stdin=subprocess.DEVNULL, pass_fds=(self._host.fileno(),),
                                            start_new_session=True)
        except OSError as e:
            self.report("%s: no window: %s. The badge goes on without it." % (PROGRAM, e))
        self.close_sockets()

    def closed(self):
        """True once a person closed the window. A window that failed is
        reported once."""
        if self.process is None:
            return False
        code = self.process.poll()
        if code == window.CLOSED:
            return True
        if code:
            self.report("%s: the window failed (code %d). The badge goes on without it; screen.png is still written."
                        % (PROGRAM, code))
            self.process = None
        return False

    def close_sockets(self):
        for end in (self._host, self._child):
            if end is not None:
                end.close()

    def close(self):
        """Ends the window, after the emulator."""
        self.close_sockets()
        if self.process is not None:
            try:
                self.process.wait(self.WAIT)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()


def usb_port(a, folder, out, errors):
    """The host side of the badge's USB port, which says how it is used: a
    pseudo-terminal, or with --usbip a USB/IP server."""
    if a.usbip is None:
        # Beside the state folder, not in it: the emulator can write the
        # folder, and could point the port at a real device.
        usb = usbserial.UsbSerial(folder + ".usb", report=errors.say)
        out.say("%s: USB serial: %s" % (PROGRAM, usb.link))
        out.say("%s: once the launcher is up: mpremote connect %s exec 'print(6 * 7)'"
                % (PROGRAM, shlex.quote(usb.link)))
        return usb
    try:
        usb = usbip.UsbIp(a.usbip, report=errors.say)
    except (OSError, OverflowError) as e:
        raise SimError("--usbip: cannot listen on %s:%d: %s" % (usbip.ADDRESS, a.usbip, e)) from None
    option = "" if usb.port == 3240 else " --tcp-port %d" % usb.port
    out.say("%s: USB over IP: %s:%d, bus id %s. No pseudo-terminal." % (PROGRAM, usb.address, usb.port, usbip.BUSID))
    out.say("%s: once \"usbip: the badge is ready\" shows, attach it as root in a Linux virtual machine with"
            " QEMU's user network: usbip%s attach -r 10.0.2.2 -b %s" % (PROGRAM, option, usbip.BUSID))
    out.say("%s: attach again after each restart of the badge. Attaching it on your own desktop is untried;"
            " see \"USB over IP\" in tools/sim/README.md." % PROGRAM)
    out.say("%s: this console shows only the UART: what the badge prints goes to its USB serial port" % PROGRAM)
    return usb


def run(a, folder):
    """Runs the badge until it ends or a signal arrives."""
    if a.bwrap:
        probe = subprocess.run(smoke.sandbox(a.bwrap, folder) + [sys.executable, "-c", "pass"],
                               stdin=subprocess.DEVNULL, capture_output=True, text=True)
        if probe.returncode:
            raise SimError("cannot start the sandbox, so the emulator is not run. Unprivileged user namespaces may be"
                           " disabled.\n" + probe.stderr.strip())
    screen, console = os.path.join(folder, "screen.png"), os.path.join(folder, "console.log")
    remove(screen)  # an old picture must not stand in for this run's
    remove(console)
    for name in os.listdir(folder):
        if name.startswith(LEFTOVERS):
            remove(os.path.join(folder, name))
    stop = []
    shown = None

    def stopping():
        return bool(stop) or shown is not None and shown.closed()

    previous = {s: signal.signal(s, lambda *_: stop.append(True)) for s in STOP_SIGNALS}
    out, errors = Terminal(sys.stdout), Terminal(sys.stderr)
    try:
        # "x" creates the file and follows no link.
        with open(console, "xb") as log:
            out.say("%s: screen: %s (refreshed while the badge runs)" % (PROGRAM, screen))
            with usb_port(a, folder, out, errors) as usb:
                out.say("%s: stop with Ctrl-C%s" % (PROGRAM, " or close the window" if a.window else ""))
                shown = Window(a, errors.say)
                try:
                    emulator = Emulator(command(a, folder), folder, a.bwrap, usb.args + shown.args,
                                        usb.pass_fds + shown.pass_fds)
                except BaseException:
                    shown.close()
                    raise
                usb.started()
                try:
                    shown.started()
                    code = serve(emulator, [out, log], stopping, report=errors.say)
                finally:
                    if emulator.process.poll() is None:
                        emulator.kill()
                        emulator.process.wait()
                    emulator.output.close()
                    shown.close()
        failed = getattr(usb, "failed", False)  # of usbip.py: the emulator then saw only a closed socket
        if failed:
            errors.say("%s: the USB/IP server failed, see above; that ended the badge" % PROGRAM)
        if code:
            errors.say("%s: the emulator ended with code %d: %s" % (PROGRAM, code, EXITS.get(code, "error")))
        else:
            out.say("%s: state saved in %s" % (PROGRAM, folder))
    finally:
        out.close(stopping)
        errors.close(stopping)
        for s, handler in previous.items():
            signal.signal(s, handler)
    return 1 if code or failed else 0


def parser():
    p = argparse.ArgumentParser(prog="nix run .#sim --", description="Runs an emulated Tufty 2350 until Ctrl-C or"
                                                             " until its window is closed.")
    p.add_argument("--image", default="v1-candidate", metavar="NAME|FILE",
                   help="%s, or a UF2 file (default: %%(default)s)" % ", ".join(IMAGES))
    p.add_argument("--apps", metavar="DIR", help="apps folder for a new public volume (default: clock and minutely;"
                                                 " for ctf the files of the ctf-drive package)")
    p.add_argument("--state", metavar="DIR", help="the badge's state (default: zenibaos-sim/IMAGE under"
                                                  " XDG_STATE_HOME or ~/.local/state)")
    p.add_argument("--fresh", action="store_true", help="make a new flash file; the badge's data is lost")
    p.add_argument("--no-window", action="store_true", help="no window, even with a display")
    p.add_argument("--usbip", nargs="?", const=3240, type=int, metavar="PORT",
                   help="offer the USB device over USB/IP on 127.0.0.1:PORT (default 3240; 0 takes a free one),"
                        " in place of the pseudo-terminal")
    # Set by the Nix wrapper (run.nix) and the tests.
    for name in ("--emulator", "--board", "--layout", "--default-apps", "--flake", "--bwrap", "--window-python"):
        p.add_argument(name, help=argparse.SUPPRESS)
    return p


def main(argv=None, env=os.environ):
    a = parser().parse_args(argv)
    # The window needs a display; CI and the checks have none.
    display = env.get("WAYLAND_DISPLAY") or env.get("DISPLAY")
    a.window = a.window_python if display and not a.no_window else None
    lock = None
    try:
        folder, lock = open_state(a.state or default_state(a.image, env))
        uf2 = find_uf2(a.image, a.flake)
        apps = a.apps
        if apps is None:
            apps = os.path.join(nix_build(a.flake, "ctf-drive"), "apps") if a.image == "ctf" else a.default_apps
        prepare(folder, uf2, apps, a.apps is not None, a.fresh, a.layout)
        return run(a, folder)
    except (SimError, mkflash.FlashError, OSError) as e:
        say("%s: %s" % (PROGRAM, e), sys.stderr)
        return 1
    except KeyboardInterrupt:  # during a build
        return 130
    finally:
        if lock is not None:
            os.close(lock)


if __name__ == "__main__":
    sys.exit(main())

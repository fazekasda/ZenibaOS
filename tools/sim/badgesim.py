#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""An emulated badge to work with (emulator task E06). See README.md.

  nix run .#sim -- [--image NAME|FILE.uf2] [--apps DIR] [--state DIR] [--fresh]

The state folder holds the badge:

  flash.bin    its flash, saved at Ctrl-C and on a badge reset
  screen.png   the current screen
  console.log  what the last run printed
  state.json   the image and the apps the flash file was made with

The emulator is third-party code and runs in the sandbox of smoke.py: no
network, /nix/store read-only and the state folder. So it can write anything
to that folder. Nothing here follows a link in it, and only plain files are
read back.
"""

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import selectors
import signal
import stat
import subprocess
import sys
import time

import mkflash
import smoke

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


class SimError(Exception):
    pass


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
        if os.listdir(folder) and read_record(folder) is None:
            raise SimError("%s is not a state folder: it is not empty and has no state.json. Give an empty or new"
                           " folder." % folder)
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
    print("%s: building %s (a first build takes long)" % (PROGRAM, package), flush=True)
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
    new = {"firmware": firmware, "apps": apps_digest(apps), "layout": [list(p) for p in parts]}
    if fresh:
        remove(flash)
    record = read_record(folder) or {}
    old = read_plain(flash, defs["ZF_FLASH_BYTES"])
    if old is None:
        # The record first: with it a folder that holds only part of a state is
        # still a state folder.
        write_record(folder, new)
        mkflash.build(uf2, flash, apps=apps, layout=layout)
        print("%s: made a new flash file" % PROGRAM)
        return
    if len(old) != defs["ZF_FLASH_BYTES"] or record.get("layout") != new["layout"] or "apps" not in record:
        raise SimError("%s does not fit this flash layout, or state.json does not say what it was made with. --fresh"
                       " makes a new one and discards the badge's data." % flash)
    if record["apps"] != new["apps"]:
        if apps_given:
            raise SimError("the state was made with other apps than those in %s. The public volume is not replaced."
                           " --fresh makes a new flash file with these apps and discards the badge's data." % apps)
        print("%s: the state holds other apps than the default ones; --fresh takes the default ones and discards"
              " the badge's data" % PROGRAM)
    new["apps"] = record["apps"]
    if record.get("firmware") != firmware:
        mkflash.write_atomic(flash, mkflash.replace_firmware(uf2, old, layout=layout))
        write_record(folder, new)
        print("%s: the image changed: wrote the new firmware into the flash file and kept both volumes" % PROGRAM)
    else:
        print("%s: kept the flash file" % PROGRAM)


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


def serve(emulator, sinks, stopping, selector=None):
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
                print("%s: the emulator did not end; killing it" % PROGRAM, file=sys.stderr)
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
    previous = {s: signal.signal(s, lambda *_: stop.append(True)) for s in STOP_SIGNALS}
    try:
        # "x" creates the file and follows no link.
        with open(console, "xb") as log:
            print("%s: screen: %s (refreshed while the badge runs)" % (PROGRAM, screen))
            print("%s: stop with Ctrl-C" % PROGRAM, flush=True)
            emulator = Emulator(command(a, folder), folder, a.bwrap)
            try:
                code = serve(emulator, [sys.stdout.buffer, log], lambda: bool(stop))
            finally:
                if emulator.process.poll() is None:
                    emulator.kill()
                    emulator.process.wait()
                emulator.output.close()
    finally:
        for s, handler in previous.items():
            signal.signal(s, handler)
    if code:
        print("%s: the emulator ended with code %d: %s" % (PROGRAM, code, smoke.EXITS.get(code, "error")),
              file=sys.stderr)
        return 1
    print("%s: state saved in %s" % (PROGRAM, folder))
    return 0


def parser():
    p = argparse.ArgumentParser(prog="nix run .#sim --", description="Runs an emulated Tufty 2350 until Ctrl-C.")
    p.add_argument("--image", default="v1-candidate", metavar="NAME|FILE",
                   help="%s, or a UF2 file (default: %%(default)s)" % ", ".join(IMAGES))
    p.add_argument("--apps", metavar="DIR", help="apps folder for a new public volume (default: clock and minutely;"
                                                 " for ctf the files of the ctf-drive package)")
    p.add_argument("--state", metavar="DIR", help="the badge's state (default: zenibaos-sim/IMAGE under"
                                                  " XDG_STATE_HOME or ~/.local/state)")
    p.add_argument("--fresh", action="store_true", help="make a new flash file; the badge's data is lost")
    # Set by the Nix wrapper (run.nix) and the tests.
    for name in ("--emulator", "--board", "--layout", "--default-apps", "--flake", "--bwrap"):
        p.add_argument(name, help=argparse.SUPPRESS)
    return p


def main(argv=None, env=os.environ):
    a = parser().parse_args(argv)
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
        print("%s: %s" % (PROGRAM, e), file=sys.stderr)
        return 1
    except KeyboardInterrupt:  # during a build
        return 130
    finally:
        if lock is not None:
            os.close(lock)


if __name__ == "__main__":
    sys.exit(main())

# SPDX-License-Identifier: Apache-2.0
# The test script of usbipcheck.nix (emulator tasks E11, E12 and E13a). It is not a
# program of its own: the NixOS test driver runs it with `guest` and `driver`
# defined, after the lines of usbipcheck.nix that set BADGE, APPS, SCREENS,
# PAYLOAD, FAULT, HOST_FAULTS and BUTTONS, and after host_walks.py, diskcheck.py, which holds the disk tests, and
# hostcheck.py, which holds the host tests.
#
# The emulator and its USB/IP server (badgesim.py --usbip) run here, on the
# build side. The virtual machine `guest` reaches them through QEMU's user
# network as 10.0.2.2 and is the badge's computer. Every wait is for an event,
# with a generous limit, because the emulator is much slower on a small runner.
# With --usbip the console of badgesim.py has the UART only, not what the badge
# prints on USB, so the launcher is known by its screen (screen.png).
# The output is report.txt, text only.

import datetime
import hashlib
import importlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import traceback

HOST = "10.0.2.2"
BUSID = "1-1"
SERIAL = "eeeeeeeeeeee2350"  # patch 0017: the emulated chip's ID
BY_ID = "/dev/serial/by-id/usb-*_" + SERIAL + "-if00"
READY = r"usbip: the badge is ready: "
GONE = r"usbip: the badge is gone"
# The emulator's line for every reset of the badge, with or without a client.
RESETS = r"msg=reset " if FAULT != "no-reset-line" else r"msg=no-such-reset "
BLOCKS, BLOCK = 3072, 4096  # docs/usb-disk.md

sys.path.insert(0, os.path.dirname(BADGE[0]))
smoke = importlib.import_module("smoke")
screens = {
    f[:-4]: smoke.read_ppm(os.path.join(folder, f))
    for folder in SCREENS
    for f in os.listdir(folder)
    if f.endswith(".ppm")
}
report = ["tufty2350-sim-usbip"]
if FAULT:
    report.append("planted fault: " + FAULT)
work = tempfile.mkdtemp(prefix="usbip-")
console_path = os.path.join(work, "console.log")
started = time.monotonic()


def seconds(n):
    """A limit for the test driver, which deprecates bare numbers."""
    return datetime.timedelta(seconds=n)


def drive_commands():
    """(count, longest seconds, its name, longest write) of the SCSI commands
    in the guest's trace."""
    trace = guest.succeed("cat /sys/kernel/tracing/trace", timeout=seconds(300))
    line = r"(\d+\.\d+): scsi_dispatch_cmd_(start|done): host_no=(\d+) .*?cmnd=\((\w+)"
    begun, count, longest, name, write = {}, 0, 0.0, "none", 0.0
    for when, kind, host, command in re.findall(line, trace):
        if kind == "start":
            begun[host] = float(when)
        elif host in begun:  # usb-storage takes one command at a time
            took = float(when) - begun.pop(host)
            count += 1
            if command.startswith("WRITE"):
                write = max(write, took)
            if took > longest:
                longest, name = took, command
    return count, longest, name, write


def say(line):
    line = "%7.1f s  %s" % (time.monotonic() - started, line)
    report.append(line)
    print(line, flush=True)


def console():
    with open(console_path, "rb") as f:
        return f.read().decode(errors="replace")


def wait_console(pattern, count=1, limit=300):
    """Waits until the badge's and the server's output has the pattern count
    times."""
    end = time.monotonic() + limit
    while len(re.findall(pattern, console())) < count:
        assert badge.poll() is None, "badgesim ended with code %s" % badge.returncode
        assert time.monotonic() < end, "no %r (number %d) in %d s" % (pattern, count, limit)
        time.sleep(0.2)


def shows(name):
    """Whether screen.png is the screen of this name (smoke_screens.py)."""
    path = os.path.join(work, "state", "screen.png")
    if not os.path.isfile(path):
        return False
    found = smoke.read_png(path)
    return any(smoke.difference(f, found) is None for f in smoke.variants(screens, name))


def wait_screen(name, limit=300):
    end = time.monotonic() + limit
    while not shows(name):
        assert badge.poll() is None, "badgesim ended with code %s" % badge.returncode
        assert time.monotonic() < end, "the screen did not show the %s in %d s" % (name, limit)
        time.sleep(0.5)


def attach():
    guest.succeed("usbip --tcp-port %s attach -r %s -b %s" % (port, HOST, BUSID), timeout=seconds(300))


def attach_state():
    """Prints what the guest's kernel does when an attach leads to no device.
    The first commands need no lock of the USB core, which a stuck hub worker
    holds. Each command has its own limit."""
    for title, command in (
        # w: the blocked tasks with their stacks. The hub worker is one if it
        # hangs, and it is not if the hub sleeps.
        ("blocked tasks", "echo w > /proc/sysrq-trigger; sleep 1; dmesg | tail -n 300"),
        ("ports of the virtual hub", "cat /sys/devices/platform/vhci_hcd.0/status"),
        (
            "power state of the virtual hub",
            "cd /sys/bus/usb/devices; for d in $(basename -a /sys/devices/platform/vhci_hcd.0/usb[0-9]*); do"
            " grep -H . $d/power/runtime_status $d/power/runtime_usage $d/power/control; done",
        ),
        ("USB devices", "ls /sys/bus/usb/devices"),
        ("usbip port", "usbip port"),
    ):
        try:
            _, out = guest.execute("timeout -k 5 20 sh -c '%s' 2>&1" % command, timeout=seconds(30))
        except Exception as e:  # the check fails with the first error, not with this one
            out = "no answer: %r" % e
        print("---- %s\n%s" % (title, out), flush=True)


def enumerated(what, command):
    """Waits until the guest has made a device of the badge that it attached.
    That took 3 s at most in the CI runs of 28 December 2026 that were looked
    at. It takes about 11 s after a cancel that _answer_old() of usbip.py
    answers. Linux ends a control transfer after 5 s and tries again a few
    times, so 120 s have room for that too."""
    try:
        guest.wait_until_succeeds(command, timeout=seconds(120))
    except Exception:
        say("the guest has no %s after the attach" % what)
        attach_state()
        raise


def serial_port():
    """Waits for the serial port and returns its stable name."""
    enumerated("serial port", "test -c " + BY_ID)
    name = guest.succeed("ls " + BY_ID).strip()
    assert guest.succeed("readlink -f " + name).strip().startswith("/dev/ttyACM"), name
    return name


def python(name, code, options="", resume=False):
    """Runs code on the badge with mpremote; resume keeps the Python state."""
    mode = "resume " if resume else ""
    command = "timeout 240 mpremote connect %s %sexec %s'%s'" % (name, mode, options, code)
    return guest.succeed(command, timeout=seconds(300))


def drive():
    """Waits for the badge's disk and returns it. It is the only USB disk."""
    found = "lsblk -dnpo NAME,TRAN | awk '$2 == \"usb\" { print $1 }'"
    enumerated("drive", "test -n \"$(%s)\"" % found)
    return guest.succeed(found).strip()


def sectors(disk):
    return int(guest.succeed("cat /sys/block/%s/size" % os.path.basename(disk)))


def unplugged():
    """Waits until Linux has removed the device."""
    guest.wait_until_succeeds("! ls " + BY_ID, timeout=seconds(300))
    guest.wait_until_succeeds("! lsblk -dno TRAN | grep -q usb", timeout=seconds(300))


def seen(pattern):
    """How often the badge's and the server's output has the pattern."""
    return len(re.findall(pattern, console()))


def only_known_resets():
    """Fails if the badge was reset more often than the test asked for. An
    extra one can come after restarted() has looked, so each later restart and
    the end of the test look again."""
    now = seen(RESETS)
    assert now == known_resets, "%d resets of the badge, the test asked for %d" % (now, known_resets)


def counts():
    """What restarted() starts from. Take it before the restart."""
    only_known_resets()
    return seen(GONE), seen(READY)


def restarted(before, attached=True):
    """Waits until the badge has been reset, once, and is offered again. attached
    says that the guest had the badge. Python may still boot then: a program
    that goes on over the serial port waits for a screen of the new boot first."""
    global known_resets
    gone, ready = before
    known_resets += 1
    wait_console(RESETS, known_resets)
    if attached:  # without a client the server does not say "gone"
        wait_console(GONE, gone + 1)
        unplugged()
    wait_console(READY, ready + 1)
    only_known_resets()


def paint(tty):
    """Makes the whole screen red. The panel keeps its picture over a reset, so
    only then is a screen of the shell known to be of the next boot."""
    colour = "0x001F" if FAULT == "not-red" else "0xF800"
    python(tty, "import _zeniba_board as b; b.fill(0, 0, 160, 120, %s); b.present()" % colour)
    end = time.monotonic() + 300
    while set(smoke.read_png(os.path.join(work, "state", "screen.png"))) != {0xF800}:
        assert badge.poll() is None, "badgesim ended with code %s" % badge.returncode
        assert time.monotonic() < end, "the screen did not turn red"
        time.sleep(0.5)


def request_disk_mode(tty):
    """The badge resets while mpremote still waits for the answer, so its exit
    code says nothing. The reset, which restarted() waits for, does."""
    guest.execute(
        "timeout 240 mpremote connect %s exec --no-follow 'import zeniba_disk; zeniba_disk.request()'" % tty,
        timeout=seconds(300),
    )


def enter_disk_mode(tty):
    """Asks for disk mode over the serial port and attaches again. Returns the
    drive."""
    before = counts()
    request_disk_mode(tty)
    restarted(before)
    attach()
    return disk_drive()


def disk_drive():
    """Waits for the drive of a badge in disk mode and returns it."""
    disk = drive()
    guest.wait_until_succeeds(
        "test $(cat /sys/block/%s/size) = %d" % (os.path.basename(disk), BLOCKS * BLOCK // 512), timeout=seconds(300)
    )
    return disk


def eject(disk):
    """Ejects the drive and waits until the badge is offered again. The caller
    waits for the screen."""
    before = counts()
    guest.succeed("eject " + disk, timeout=seconds(300))
    restarted(before)


def pulled():
    """A command for the guest that pulls the cable, after a look that no
    program has the serial port open: a close that the pull cuts can hang (see
    "A hang in Linux" in README.md). It ends with 4 if one has."""
    return "[ -z \"$(find /proc/[0-9]*/fd -lname '/dev/ttyACM*' 2>/dev/null)\" ] || exit 4; usbip detach -p 0"


def check_kernel(part):
    """Reports the longest drive commands since the last call and fails on a
    line of trouble in the guest's kernel log."""
    count, longest, name, write = drive_commands()
    assert count, "no SCSI command in the trace"
    say("%s: longest of %d drive commands: %.3f s (%s); longest write %.3f s" % (part, count, longest, name, write))
    for pattern in ("reset full-speed USB device", "device descriptor read", "error -110", "timing out command"):
        n = int(guest.succeed("dmesg | grep -c '%s' || true" % pattern))
        report.append("lines of the guest's kernel log with '%s': %d" % (pattern, n))
        assert n == 0, guest.succeed("dmesg | grep -B5 '%s'" % pattern)
    forget()


def forget():
    """Clears the guest's kernel log and SCSI trace."""
    guest.succeed("dmesg -C && echo > /sys/kernel/tracing/trace")


def files(root):
    """{relative path: SHA-256} of the files of a folder of the build side."""
    result = {}
    for folder, _, names in os.walk(root, followlinks=True):
        for name in names:
            path = os.path.join(folder, name)
            with open(path, "rb") as f:
                result[os.path.relpath(path, root)] = hashlib.sha256(f.read()).hexdigest()
    return result


def guest_files(root):
    """The same of a folder in the guest."""
    out = guest.succeed("cd %s && find . -type f -exec sha256sum {} +" % root, timeout=seconds(300))
    return {line.split("  ", 1)[1].removeprefix("./"): line.split()[0] for line in out.splitlines()}


console_file = open(console_path, "wb")
buttons = os.path.join(work, "buttons")
os.mkfifo(buttons)
# badgesim.py runs this in place of python for window.py, so that the test can
# press the badge's buttons (the panel socket, patch 0016).
panel = os.path.join(work, "panel")
with open(panel, "w") as f:
    f.write('#!/bin/sh\nshift\nexec %s %s "$@"\n' % (sys.executable, BUTTONS))
os.chmod(panel, 0o700)
# The virtual machine boots while the badge does.
guest.start()
badge = subprocess.Popen(
    [sys.executable, *BADGE, "--state", os.path.join(work, "state"), "--usbip", "0", "--window-python", panel],
    stdin=subprocess.DEVNULL,
    stdout=console_file,
    stderr=subprocess.STDOUT,
    env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1", DISPLAY="none", PANEL_BUTTONS=buttons),
    start_new_session=True,
)
passed = False
try:
    with subtest("the emulated badge boots and is offered"):
        wait_console(r"USB over IP: 127\.0\.0\.1:(\d+), bus id 1-1", limit=600)
        port = re.findall(r"USB over IP: 127\.0\.0\.1:(\d+),", console())[0]
        wait_console(READY, limit=600)  # 131 s on a busy runner of CI
        known_resets = seen(RESETS)
        say("the badge is ready and offered")
        wait_screen("launcher")
        say("the screen shows the launcher")
        guest.wait_for_unit("multi-user.target")
        say("the virtual machine is up, Linux " + guest.succeed("uname -r").strip())
        # Every SCSI command with its times, to know how close the drive comes
        # to Linux's limit of 30 s.
        guest.succeed("cd /sys/kernel/tracing && echo 8192 > buffer_size_kb && echo 1 > events/scsi/enable")

    with subtest("attach: the serial port and Python at the prompt"):
        attach()
        tty = serial_port()
        say("attached; serial port " + tty)
        out = python(tty, "print(6 * 7)")
        assert out.strip() == "42", out
        unique = python(tty, "import machine; print(machine.unique_id().hex())").strip()
        assert unique == SERIAL, unique
        assert guest.succeed("cat /sys/bus/usb/devices/*-*/serial").split().count(SERIAL) == 1
        say("Python answers over it; machine.unique_id() is " + unique)

    with subtest("a normal boot has a drive without a medium"):
        disk = drive()
        assert sectors(disk) == 0, sectors(disk)
        guest.fail("dd if=%s of=/dev/null bs=4096 count=1" % disk)
        say("the drive %s has no medium" % disk)

    with subtest("disk mode: the drive holds the files of the flash image"):
        paint(tty)  # so that the launcher's screen after the eject is new
        disk = enter_disk_mode(tty)
        say("the badge restarted into disk mode, which is an unplug for Linux")
        assert int(guest.succeed("blockdev --getss " + disk)) == BLOCK
        assert int(guest.succeed("blockdev --getsize64 " + disk)) == BLOCKS * BLOCK
        kind = guest.succeed("blkid -p -o value -s TYPE " + disk, timeout=seconds(300)).strip()
        assert kind == "vfat", kind
        say("the drive %s has %d blocks of %d bytes and a %s file system" % (disk, BLOCKS, BLOCK, kind))
        guest.succeed("mkdir -p /mnt/badge && mount -o ro %s /mnt/badge" % disk, timeout=seconds(300))
        want, got = files(APPS), guest_files("/mnt/badge/apps")
        assert want and want == got, (want, got)
        guest.succeed("umount /mnt/badge", timeout=seconds(300))
        say("a read-only mount shows the %d files of the flash image's apps" % len(want))

    with subtest("eject goes back to the launcher"):
        eject(disk)
        wait_screen("launcher")
        say("eject restarted the badge into the launcher")
        attach()
        tty = serial_port()
        # The first soft reset after an eject once restarted a badge ("Spent
        # watchdog fault" in docs/evidence/station-rc1-h01-report.md).
        assert python(tty, "print(6 * 7)").strip() == "42"
        assert seen(RESETS) == known_resets, "the first soft reset after the eject restarted the badge"
        assert sectors(drive()) == 0
        say("attached again; the serial port answers and the drive has no medium")

    with subtest("detach and attach again without a restart"):
        # A global of the badge's Python, which a restart would lose.
        python(tty, "kept = 1234", resume=True)
        guest.succeed(pulled(), timeout=seconds(300))
        unplugged()
        wait_console(READY, 4)
        attach()
        tty = serial_port()
        out = python(tty, "print(kept)", resume=True)
        assert out.strip() == "1234", "the badge restarted: " + out
        say("detached and attached again; the badge did not restart")
        guest.succeed(pulled(), timeout=seconds(300))
        unplugged()
        wait_console(READY, 5)

    with subtest("the guest's kernel saw no trouble"):
        check_kernel("serial port and drive")

    # No other run leaves a part out.
    if FAULT not in HOST_FAULTS:
        disk_tests()
    host_tests()

    with subtest("stop"):
        only_known_resets()
        badge.send_signal(signal.SIGINT)
        assert badge.wait(300) == 0, "badgesim ended with code %d" % badge.returncode
        assert "sim: state saved in" in console()
        say("Ctrl-C saved the flash file and ended the emulator")
    passed = True
except BaseException:
    say("FAIL: " + traceback.format_exc(limit=8))
    print(console()[-20000:])
    raise
finally:
    if badge.poll() is None:
        badge.kill()
    badge.wait()
    console_file.close()
    text = console()
    for kind, pattern in (
        ("of the server's enumeration", r"the badge is ready: .*longest control transfer (\d+\.\d+) s"),
        ("that Linux waited for", r"(?:the client left|the badge is gone).*longest control transfer (\d+\.\d+) s"),
    ):
        values = [float(v) for v in re.findall(pattern, text)]
        if values:
            report.append("longest control transfer %s: %.3f s" % (kind, max(values)))
    report.append("result: %s" % ("ok" if passed else "FAIL"))
    with open(os.path.join(driver.out_dir, "report.txt"), "w") as f:
        f.write("\n".join(report) + "\n")

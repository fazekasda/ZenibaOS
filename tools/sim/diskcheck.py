# SPDX-License-Identifier: Apache-2.0
# The disk mode tests of usbipcheck.nix (emulator task E12). usbipcheck.py
# follows this file in the same test script: it defines the helpers used here
# and calls disk_tests().
#
# The guest's desktop copies an app that the flash image does not hold to the
# badge's drive (PAYLOAD), ejects it, and the app is started with the badge's
# buttons. Then the cable is pulled in the middle of a copy, twice: once the
# badge stays in disk mode and the copy is repaired, once the badge is reset.

DISK = "/mnt/badge"
# What a desktop (udisks) passes for a FAT drive.
MOUNT = "mount -t vfat -o nosuid,nodev,shortname=mixed,utf8=1,flush%s %s " + DISK
COPY = (
    "cp -r /etc/disktest/apps/disktest /mnt/badge/apps/ && cp /etc/disktest/assets/disktest.bin /mnt/badge/assets/"
    " && sync"
)
REMOVE = "rm -rf /mnt/badge/apps/disktest /mnt/badge/assets/disktest.bin && sync"
# Sectors of the copy that the badge has written when the cable is pulled.
PULL_SECTORS = 512


def press(name):
    """Presses one button of the badge. It fails at once, and does not wait,
    if panelbuttons.py no longer reads."""
    fifo = os.open(buttons, os.O_WRONLY | os.O_NONBLOCK)
    try:
        os.write(fifo, ("press %s\nrelease %s\n" % (name, name)).encode())
    finally:
        os.close(fifo)


def expected_files():
    """{path on the drive: SHA-256} after a whole copy."""
    want = files(PAYLOAD)
    want.update({"apps/" + path: digest for path, digest in files(APPS).items()})
    return want


def mount(disk, read_only=False):
    guest.succeed("mkdir -p %s && %s" % (DISK, MOUNT % (",ro" if read_only else "", disk)), timeout=seconds(300))


def unmount():
    guest.succeed("umount " + DISK, timeout=seconds(300))


def fresh_hashes(disk):
    """The hashes on the drive, read from the badge and not from a cache."""
    guest.succeed("echo 3 > /proc/sys/vm/drop_caches")
    mount(disk, read_only=True)
    got = guest_files(DISK)
    unmount()
    return got


def wrong(got):
    """The files of a whole copy that are absent or differ in got."""
    return sorted(path for path, digest in expected_files().items() if got.get(path) != digest)


def copy_app(disk):
    mount(disk)
    guest.succeed(COPY, timeout=seconds(600))  # 68 s on a busy runner of CI
    if FAULT == "copy-byte":  # one byte of a copied file changes on the way
        guest.succeed("printf x | dd of=%s/assets/disktest.bin conv=notrunc bs=1 seek=70000 && sync" % DISK)
    unmount()
    bad = wrong(fresh_hashes(disk))
    assert not bad, "differ on the drive: %s" % bad


def sectors_written(disk):
    return int(guest.succeed("awk '{ print $7 }' /sys/block/%s/stat" % os.path.basename(disk)))


def describe(disk, paths):
    """What is on the drive in place of each of these files of the copy."""
    mount(disk, read_only=True)
    found = guest.succeed("cd %s && find . -type f -exec stat -c '%%s %%n' {} +" % DISK, timeout=seconds(300))
    unmount()
    sizes = {line.split(" ", 1)[1].removeprefix("./"): int(line.split()[0]) for line in found.splitlines()}
    out = []
    for path in paths:
        whole = os.path.getsize(os.path.join(PAYLOAD, path))
        if path not in sizes:
            out.append("%s is absent" % path)
        elif sizes[path] != whole:
            out.append("%s has %d of %d bytes" % (path, sizes[path], whole))
        else:
            out.append("%s has its %d bytes but other content" % (path, whole))
    return "; ".join(out)


def pull_during_copy(disk):
    """Starts a copy and pulls the cable while the badge writes it."""
    mount(disk)
    guest.succeed(REMOVE, timeout=seconds(300))
    total = sum(os.path.getsize(os.path.join(f, n)) for f, _, names in os.walk(PAYLOAD) for n in names) // 512
    before = sectors_written(disk)
    ready = seen(READY)
    guest.succeed("rm -f /tmp/copy.rc; (%s; echo $? > /tmp/copy.rc) > /tmp/copy.log 2>&1 < /dev/null &" % COPY)
    # One command in the guest, so that nothing runs between the last look
    # and the pull. It fails with 3 if the copy is over first.
    stat = "awk '{ print $7 }' /sys/block/%s/stat" % os.path.basename(disk)
    status, out = guest.execute(
        "while [ $(($(%s) - %d)) -lt %d ]; do [ -e /tmp/copy.rc ] && exit 3; sleep 0.05; done;"
        " [ ! -e /tmp/copy.rc ] || exit 3; %s; %s" % (stat, before, PULL_SECTORS, stat, pulled()),
        timeout=seconds(300),
    )
    assert status != 3, "the copy finished before the cable was pulled"
    assert status != 4, "a program had the serial port open at the pull"
    assert status == 0, "usbip detach failed: " + out
    written = int(out.split()[0]) - before
    assert PULL_SECTORS <= written < total, "%d of %d sectors written at the pull" % (written, total)
    guest.wait_until_succeeds("test -e /tmp/copy.rc", timeout=seconds(300))
    code = guest.succeed("cat /tmp/copy.rc").strip()
    guest.succeed("umount -l " + DISK)
    unplugged()
    say("cable pulled with %d of at least %d sectors written; the copy then ended with %s" % (written, total, code))
    wait_console(READY, ready + 1)


def fsck(disk, options):
    """(exit code, output) of fsck.vfat. Its input is closed: with the test
    driver's shell as input it did not end. Likely, not proven: the driver's
    shell reads from a terminal, fsck.fat sets that terminal's mode when it
    starts, also with -n, and `timeout` runs it in another process group, so
    SIGTTOU stops it."""
    status, out = guest.execute("fsck.vfat %s %s < /dev/null 2>&1" % (options, disk), timeout=seconds(300))
    return status, out.strip()


def say_lines(text, most=30):
    lines = text.splitlines()
    report.extend("    " + line for line in lines[:most])
    if len(lines) > most:
        report.append("    ... %d more lines" % (len(lines) - most))


def badge_hashes(tty):
    """Checks on the badge, in its own Python, that the files are whole."""
    want = expected_files()
    code = "\n".join(
        (
            "import hashlib, binascii",
            "for p in %s:" % json.dumps(sorted(want)),
            '    h = hashlib.sha256()',
            '    with open("/system/" + p, "rb") as f:',
            "        while True:",
            "            b = f.read(4096)",
            "            if not b:",
            "                break",
            "            h.update(b)",
            '    print(binascii.hexlify(h.digest()).decode(), p)',
        )
    )
    out = python(tty, code)
    got = {line.split()[1]: line.split()[0] for line in out.splitlines() if line.strip()}
    assert got == want, "differ on the badge: %s" % wrong(got)
    say("the badge's own SHA-256 of all %d files matches" % len(want))


def start_app():
    """Starts the copied app from the launcher with the badge's buttons."""
    wait_screen("disk-launcher")
    press("down")
    wait_screen("disk-selected")
    press("a")
    wait_screen("disk-app")
    say("DOWN and A started the copied app from the launcher; its screen shows the sum of its copied files")


def private_volume(flash_layout):
    """The private partition of the badge's flash file, as saved at its last
    reset."""
    with open(os.path.join(work, "state", "flash.bin"), "rb") as f:
        f.seek(flash_layout["ZF_PRIVATE_OFFSET"])
        return hashlib.sha256(f.read(flash_layout["ZF_PRIVATE_BYTES"])).hexdigest()


def left_over(tty):
    """The files of the copy as the badge itself sees them, with their sizes."""
    code = "\n".join(
        (
            "import os",
            "for p in %s:" % json.dumps(sorted(files(PAYLOAD))),
            "    try:",
            '        print(p, os.stat("/system/" + p)[6])',
            "    except OSError:",
            '        print(p, "absent")',
        )
    )
    return "; ".join(python(tty, code).splitlines())


# Where a screen says what it is and that its first entry is selected: (x, y)
# ranges of pixels. The launcher has the name of the selected app below the
# icons, "Clock" for the first. Recovery has "1/N" in its title, taken here
# without the N, which depends on the state of the volumes. The rest of the
# picture is not known after a cut copy, and the selected icon hops.
FIRST_ENTRY = {
    "launcher": ((range(200), range(26)), (range(320), range(148, 164))),
    "recovery": ((range(304), range(26)),),
}


def at_first_entry(name):
    """Whether screen.png is this screen with its first entry selected."""
    found = smoke.read_png(os.path.join(work, "state", "screen.png"))
    return all(found[y * smoke.WIDTH + x] == screens[name][y * smoke.WIDTH + x]
               for xs, ys in FIRST_ENTRY[name] for y in ys for x in xs)


def boot_screen():
    """Waits for the launcher or recovery after a RESET and returns its name."""
    end = time.monotonic() + 300
    while True:
        for name in FIRST_ENTRY:
            if at_first_entry(name):
                return name
        assert badge.poll() is None, "badgesim ended with code %s" % badge.returncode
        assert time.monotonic() < end, "no launcher and no recovery screen after RESET"
        time.sleep(0.5)


def disk_tests():
    mkflash = importlib.import_module("mkflash")
    flash_layout = mkflash.read_layout(BADGE[BADGE.index("--layout") + 1])[1]
    forget()

    with subtest("disk mode: copy an app, eject, start it with the buttons"):
        attach()
        disk = enter_disk_mode(serial_port())
        private = private_volume(flash_layout)
        mount(disk)
        assert not os.path.exists(os.path.join(APPS, "disktest"))
        guest.succeed("test ! -e %s/apps/disktest" % DISK)
        unmount()
        begun = time.monotonic()
        copy_app(disk)
        say("copied the app and a large asset in %.0f s; a fresh mount shows the same hashes" % (time.monotonic() - begun))
        eject(disk)
        start_app()
        attach()
        badge_hashes(serial_port())
        check_kernel("copy and eject")

    with subtest("cable pulled during a copy: the badge stays in disk mode"):
        disk = enter_disk_mode(serial_port())
        # The server says "gone" only to an attached client, and after the pull
        # there is none. So the emulator's own reset lines are counted.
        resets = seen(RESETS)
        assert resets, "the console shows no reset, so their number proves nothing"
        pull_during_copy(disk)
        if FAULT == "reset-after-pull":  # the badge restarts, into disk mode again
            ready = seen(READY)
            press("reset")
            press("reset")
            wait_console(READY, ready + 1)
        attach()
        disk = disk_drive()
        say("attached again: the badge did not restart and the drive is there")
        status, out = fsck(disk, "-n")
        say("fsck.vfat -n after the pull: exit code %d" % status)
        say_lines(out)
        got = fresh_hashes(disk)
        assert seen(RESETS) == resets, "the badge restarted: %d resets before the pull, %d now" % (resets, seen(RESETS))
        say("no reset of the badge since before the pull")
        bad = wrong(got)
        assert bad, "every file arrived, so the pull did not cut the copy"
        kept = {path: digest for path, digest in expected_files().items() if path.startswith("apps/clock/")}
        assert all(got.get(path) == digest for path, digest in kept.items()), "the clock app changed"
        say("%d files of the copy are not whole: %s" % (len(bad), describe(disk, bad)))
        say("the clock app, which was there before, is whole")
        status, out = fsck(disk, "-a")
        say("fsck.vfat -a: exit code %d" % status)
        say_lines(out)
        status, out = fsck(disk, "-n")
        say("fsck.vfat -n after the repair: exit code %d" % status)
        say_lines(out)
        assert status == 0, out
        forget()
        mount(disk)
        guest.succeed(REMOVE, timeout=seconds(300))
        unmount()
        copy_app(disk)
        status, out = fsck(disk, "-n")
        assert status == 0, out
        say("removed the partial copy, copied again: the hashes match and fsck.vfat finds nothing")
        eject(disk)
        start_app()
        attach()
        badge_hashes(serial_port())
        check_kernel("repair and second copy")

    with subtest("cable pulled during a copy, then RESET"):
        disk = enter_disk_mode(serial_port())
        pull_during_copy(disk)
        before = counts()
        press("reset")
        restarted(before, attached=False)
        found = boot_screen()
        say("RESET without the cable: the badge shows its %s screen" % found)
        end = time.monotonic() + 300
        # It takes a button, so it did not hang. Nothing else changes these
        # pixels.
        press("down")
        while at_first_entry(found):
            assert time.monotonic() < end, "DOWN changed nothing on the screen"
            time.sleep(0.5)
        press("up")
        while not at_first_entry(found):
            assert time.monotonic() < end, "UP did not select the first entry again"
            time.sleep(0.5)
        say("DOWN moves its selection and UP moves it back")
        forget()
        attach()
        tty = serial_port()
        out = python(tty, "import zeniba_volumes as v; r = v.report(); print(r[\"public\"], r[\"private\"])").strip()
        say("the badge's volume states, public and private: " + out)
        assert out.split()[1] == "mounted", out
        say("what the badge has of the cut copy: " + left_over(tty))
        assert sectors(drive()) == 0
        check_kernel("after the cable pull and RESET")
        if FAULT == "private-file":  # something writes to the private volume
            python(tty, 'f = open("/planted.bin", "w"); f.write("x" * 20000); f.close()')
        # The emulator saves flash.bin at a reset. One more, so that the file
        # also holds what the boot after the cut, and all since, wrote.
        paint(tty)
        before = counts()
        if FAULT == "reset-to-disk":  # one reset, which does not end in the shell
            request_disk_mode(tty)
        else:
            press("reset")
        if FAULT == "double-reset":
            press("reset")
        restarted(before)
        assert private_volume(flash_layout) == private, "the private volume changed"
        say("the private partition of the flash file is as before the first copy, also after that boot")
        # host_tests() goes on with mpremote, which fails while Python boots.
        say("after that RESET the badge shows its %s screen" % boot_screen())

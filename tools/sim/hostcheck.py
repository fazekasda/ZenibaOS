# SPDX-License-Identifier: Apache-2.0
# The host tests of usbipcheck.nix (emulator task E13a, hardware steps H8.3,
# H8.4 and H8.6). Like diskcheck.py it is a part of one test script: it follows
# host_walks.py and diskcheck.py, and usbipcheck.py calls host_tests().
#
# Linux formats the badge's drive, writes a package with a name outside ASCII
# and one in capitals, and then writes broken Wi-Fi files.

NEW_APPS = DISK + "/apps"
# The badge's code page 437 names, in the order that Linux made the folders.
BADGE_NAMES = [b"Caf\x82", b"CLOCK", b"disktest"]


def walk(name, buttons_of_walk):
    """Presses each button and waits for the screen that it brings
    (host_screens.py)."""
    for i, button in enumerate(buttons_of_walk.split(), 1):
        press(button)
        wait_screen("%s-%d" % (name, i))


def literal(data):
    """A Python bytes literal without single quotes, for python()."""
    return 'b"%s"' % "".join(chr(c) if 32 <= c < 127 and c not in b"\"'\\" else "\\x%02x" % c for c in data)


def boot_lines(tty, last):
    """Restarts the badge's Python from its prompt, so that main.py runs again
    with the serial port open, and returns what the badge printed up to the
    line with `last`. A boot after a reset prints the same, but nothing has the
    port open then and the lines are lost."""
    guest.succeed("stty -F %s raw -echo && : > /tmp/boot.log" % tty, timeout=seconds(300))
    reader = guest.succeed("cat %s > /tmp/boot.log 2>/dev/null < /dev/null & echo $!"
                           % ("/dev/null" if FAULT == "no-reader" else tty)).strip()
    # Until it has the port open, the badge's answer is lost.
    status, _ = guest.execute(
        "timeout 60 sh -c 'until find /proc/%s/fd -lname \"/dev/ttyACM*\" | grep -q .; do sleep 0.1; done'" % reader)
    assert status == 0, "no program reads the serial port"
    try:
        # Ctrl-C leaves whatever runs, Ctrl-D is the soft reset of the prompt.
        guest.succeed("printf '\\r\\x03\\x03' > " + tty, timeout=seconds(300))
        guest.wait_until_succeeds("grep -q '>>> ' /tmp/boot.log", timeout=seconds(300))
        guest.succeed("printf '\\x04' > " + tty, timeout=seconds(300))
        guest.wait_until_succeeds("grep -q '%s' /tmp/boot.log" % last, timeout=seconds(300))
        return guest.succeed("cat /tmp/boot.log")
    finally:
        # No program may have the port open when the badge restarts or the
        # emulator is stopped.
        guest.succeed("kill " + reader)
        guest.wait_until_fails("kill -0 " + reader, timeout=seconds(300))


def saved_selection(tty, resume=False):
    out = python(
        tty, 'import zeniba_settings as s; r = s.load(); print(r["source"], r["foreground"], r["worker"])',
        resume=resume)
    return out.split()


def names_of_clock():
    """The two folders that Linux copies the clock app to. The screens expect
    Café and CLOCK."""
    cafe = "Cafe" if FAULT == "cafe-without-accent" else "Café"
    return (cafe, "Clock" if FAULT == "clock-lower-case" else "CLOCK")


def expected_names():
    """{path on the drive: SHA-256} of what Linux writes after the format."""
    clock = {path.removeprefix("clock/"): digest for path, digest in files(APPS).items()}
    want = {"apps/%s/%s" % (name, path): digest for name in names_of_clock() for path, digest in clock.items()}
    want.update({path: digest for path, digest in files(PAYLOAD).items() if path.startswith("apps/")})
    return want


def hashes_on_badge(tty, want):
    """Checks in the badge's own Python the files of {path on the drive:
    SHA-256}."""
    paths = sorted(want)
    stored = [literal(("/system/" + path).encode("cp437")) for path in paths]
    code = "\n".join(
        (
            "import hashlib, binascii",
            "for p in [%s]:" % ", ".join(stored),
            "    h = hashlib.sha256()",
            '    with open(p, "rb") as f:',
            "        while True:",
            "            b = f.read(4096)",
            "            if not b:",
            "                break",
            "            h.update(b)",
            "    print(binascii.hexlify(h.digest()).decode())",
        )
    )
    got = python(tty, code).split()
    assert got == [want[path] for path in paths], "differ on the badge: %s" % got


def write_wifi(disk, want, data):
    """Writes wifi.json and returns what the drive then holds: want and it."""
    mount(disk)
    guest.succeed("printf '%%s' '%s' > %s/wifi.json && sync" % (data, DISK), timeout=seconds(300))
    unmount()
    written = dict(want, **{"wifi.json": hashlib.sha256(data.encode()).hexdigest()})
    got = fresh_hashes(disk)
    assert got == written, "differ on the drive: %s" % got
    return written


def after_restart(label, reason, written, attached=False):
    """One more restart: a soft restart at the badge's prompt, in which the
    badge prints the reason, and the reset into disk mode, after which Linux
    finds the drive as it was written. Returns the drive. attached says that
    the guest has the badge already."""
    if not attached:
        attach()
    out = boot_lines(serial_port(), "Wi-Fi stays off")
    line = "Wi-Fi settings malformed: wifi.json: " + reason
    assert line in out, out
    assert WIFI_KEY not in out, "the badge printed the key"
    say("wifi.json '%s': at a soft restart the badge prints: %s" % (label, line))
    disk = enter_disk_mode(serial_port())
    if FAULT == "wifi-byte":  # something adds a byte to the file
        mount(disk)
        guest.succeed("printf ' ' >> %s/wifi.json && sync" % DISK)
        unmount()
    got = fresh_hashes(disk)
    assert got == written, "Linux finds other files: %s" % got
    return disk


def host_tests():
    mkflash = importlib.import_module("mkflash")
    flash_layout = mkflash.read_layout(BADGE[BADGE.index("--layout") + 1])[1]
    want = expected_names()
    forget()

    with subtest("host format: the selection and the private partition stay"):
        attach()
        tty = serial_port()
        unsaved = private_volume(flash_layout)
        python(tty, 'import zeniba_settings as s; s.save("clock", None)')
        assert saved_selection(tty) == ["saved", "clock", "None"]
        disk = enter_disk_mode(tty)
        # The reset into disk mode saved the flash file.
        private = private_volume(flash_layout)
        assert private != unsaved, "the flash file does not hold the saved selection"
        mount(disk, read_only=True)
        assert guest_files(DISK + "/apps"), "there was no package before the format"
        unmount()
        volume_id = "blkid -p -o value -s UUID " + disk
        before = guest.succeed(volume_id, timeout=seconds(300)).strip()
        if FAULT != "no-format":
            guest.succeed("mkfs.fat -S 4096 %s < /dev/null && udevadm settle" % disk, timeout=seconds(300))
        after = guest.succeed(volume_id, timeout=seconds(300)).strip()
        assert before and after and before != after, "the file system was not made again: " + after
        guest.succeed("echo 3 > /proc/sys/vm/drop_caches")
        mount(disk, read_only=True)
        assert guest.succeed("ls -A " + DISK).strip() == "", "the new file system is not empty"
        unmount()
        eject(disk)
        wait_screen("host-formatted")
        say("mkfs.fat -S 4096 and eject: the launcher shows no package and that 'clock' is missing")
        assert private_volume(flash_layout) == private, "the format changed the private partition"
        attach()
        tty = serial_port()
        # resume: the state of this boot, which the shell ran in.
        out = python(tty, 'import zeniba_volumes as v; print(v.report()["public_created"])', resume=True)
        assert out.strip() == "['/system/apps', '/system/assets']", "not made by this boot: " + out
        assert saved_selection(tty, resume=True) == ["saved", "clock", "None"]
        say("this boot made apps and assets; the badge reads 'clock' back as the saved selection")
        if FAULT == "private-after-format":  # something writes to the private volume
            python(tty, 'f = open("/planted.bin", "w"); f.write("x" * 20000); f.close()')
        disk = enter_disk_mode(serial_port())
        assert private_volume(flash_layout) == private, "a boot after the format changed the private partition"
        say("the private partition is byte for byte as before the format")
        check_kernel("host format")

    label, data, reason = BROKEN_WIFI[0]
    if FAULT == "wifi-valid":
        data = '{"v": 1, "networks": []}'
    with subtest("names CLOCK and Café and a malformed wifi.json written by Linux"):
        mount(disk)
        found = guest.succeed("cd %s && find . | sort" % DISK).split()
        assert found == [".", "./apps", "./assets"], "not an empty drive: %s" % found
        for name in names_of_clock():
            guest.succeed('cp -rL --no-preserve=mode /etc/sim-apps/clock "%s/%s"' % (NEW_APPS, name))
        guest.succeed(
            "cp -r --no-preserve=mode /etc/disktest/apps/disktest %s/ && sync" % NEW_APPS, timeout=seconds(300))
        unmount()
        written = write_wifi(disk, want, data)
        eject(disk)
        wait_screen("host-clock")
        say("the saved selection 'clock' started CLOCK at boot")
        walk("names", NAMES_WALK)
        say("the launcher lists Caf? as '!' and A says to rename it; the test app still starts; Files lists")
        say("CLOCK and Caf? and refuses the latter with 'Name not readable'")
        say("wifi.json '%s': the page says the file is malformed: %s" % (label, reason))
        attach()
        tty = serial_port()
        listing = 'import os; print(os.listdir(b"/system/apps"))'
        out = python(tty, listing).strip()
        assert out == repr(BADGE_NAMES), out
        hashes_on_badge(tty, want)
        say("the badge lists %s, and its own SHA-256 of all %d files matches" % (out, len(want)))
        disk = after_restart(label, reason, written, attached=True)
        say("Linux finds every file unchanged under the name that it wrote, wifi.json too")
        check_kernel("names")

    for label, data, reason in BROKEN_WIFI[1:]:
        with subtest("a malformed wifi.json: " + label):
            written = write_wifi(disk, want, data)
            eject(disk)
            wait_screen("host-clock")
            walk(label, WIFI_WALK)
            say("wifi.json '%s': the clock, the launcher, Settings, the Wi-Fi page and Files open," % label)
            say("and the page says the file is malformed: " + reason)
            disk = after_restart(label, reason, written)
            say("Linux finds every file unchanged, wifi.json too")
            check_kernel("wifi.json " + label)

    eject(disk)

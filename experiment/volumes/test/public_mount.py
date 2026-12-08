# SPDX-License-Identifier: Apache-2.0
#
# S03 host fixture: the public FAT boot mount, its retries, the placeholder
# that keeps public writes off the private volume, release for USB disk mode
# and the confirmed format. docs/volumes.md, "Public volume", lists the cases.
import os

from s03_harness import (
    ENODEV, PRIVATE, PUBLIC, SECTOR, TAIL, VENDOR_FILES, boot, case, check, digest, digests,
    down, errno_of, fat_root_block, finish, flaky_public, make_legacy_private, make_private,
    make_vendor_fat, private_names, public_files, read, writes, at_system, owner_names, fresh,
    raw_files,
)
import sys
import vfs
import s03_harness as harness
from s03_harness import Boot
import rp2


def no_writes_twice(label, expect_state):
    d0 = digests()
    for attempt in ("boot", "retry"):
        b = boot()
        check(b.public[0] == expect_state, "%s %s: public %s (%r)" % (label, attempt, expect_state, b.public))
        check(b.writes == 0 and digests() == d0,
              "%s %s: no erase or program, every byte unchanged (%d)" % (label, attempt, b.writes))
    return b


def refuses_public_writes(b, label):
    """With the public volume unusable, nothing under /system reaches flash
    or the private volume."""
    d0, w0 = digests(), writes()

    def write():
        with open("/system/wifi.json", "w") as f:
            f.write("{}")

    check(errno_of(write) == ENODEV, "%s: open('/system/wifi.json', 'w') fails with ENODEV" % label)
    check(errno_of(lambda: os.mkdir("/system/apps")) == ENODEV, "%s: mkdir under /system fails with ENODEV" % label)
    check(errno_of(lambda: os.listdir("/system")) == ENODEV, "%s: listing /system fails with ENODEV" % label)
    check(errno_of(lambda: os.stat("/system/apps")) == ENODEV, "%s: stat under /system fails with ENODEV" % label)
    check(errno_of(lambda: os.remove("/system/main.py")) == ENODEV, "%s: remove under /system fails" % label)
    check(errno_of(b.zv.require_public) == ENODEV and not b.zv.public_available(),
          "%s: require_public() raises ENODEV" % label)
    check(b.zv.report()["wifi_file"] == "unavailable", "%s: the Wi-Fi file is reported unavailable" % label)
    if b.zv.private_available():
        check("system" not in private_names(), "%s: the private volume gained no 'system' entry" % label)
    check(writes() == w0 and digests() == d0, "%s: nothing written" % label)


# ---- a vendor volume: owner files kept, nothing written ----
case("vendor public FAT, blank private", private=False)
make_vendor_fat()
fat0 = digest(PUBLIC)
b = boot()
check(b.private[0] == b.zs.FORMATTED and b.public[0] == b.zv.MOUNTED,
      "vendor: private formatted, public mounted (%r, %r)" % (b.private, b.public))
check(digest(PUBLIC) == fat0, "vendor: the public mount and listing wrote nothing to the public partition")
check(public_files(VENDOR_FILES) == VENDOR_FILES, "vendor: every owner file reads back byte-identical")
check(b.zv.report()["public_created"] == [] and b.zv.report()["public_issues"] == [],
      "vendor: apps/ and assets/ exist, nothing created")
check(not b.zv.needs_recovery() and b.zv.public_available(), "vendor: no recovery needed, public available")
check(b.zv.report()["wifi_file"] == "absent", "vendor: no Wi-Fi file yet, reported absent")
check(sorted(os.listdir(b.zv.APPS_DIR)) == ["clock"], "vendor: APPS_DIR lists the vendor app")
down()
b = no_writes_twice("vendor, mounted volume", "mounted")
# A write through the mounted volume reaches the public partition only.
priv0, tail0 = digest(PRIVATE), digest(TAIL)
b.zv.require_public()
with open(b.zv.WIFI_FILE, "w") as f:
    f.write('{"ssid": "home"}')
check(digest(PRIVATE) == priv0 and digest(TAIL) == tail0 and digest(PUBLIC) != fat0,
      "vendor: a write to WIFI_FILE changes the public partition only")
b = boot()
check(read(b.zv.WIFI_FILE) == b'{"ssid": "home"}' and b.zv.report()["wifi_file"] == "present",
      "vendor: the Wi-Fi file survives a reboot and is reported present")
check(public_files(VENDOR_FILES) == VENDOR_FILES, "vendor: owner files unchanged after the write")
down()

# ---- missing layout directories ----
case("FAT without apps/ and assets/")
owner = {"secrets.py": VENDOR_FILES["secrets.py"], "notes.txt": b"mine\n"}
make_vendor_fat(owner, ())
b = boot()
check(b.public[0] == b.zv.MOUNTED and sorted(b.zv.report()["public_created"]) == ["/system/apps", "/system/assets"],
      "layout: both directories created (%r)" % (b.zv.report(),))
check(public_files(owner) == owner and sorted(os.listdir("/system")) == ["apps", "assets", "notes.txt", "secrets.py"],
      "layout: owner files kept byte-identical (%r)" % (os.listdir("/system"),))
check(b.writes > 0, "layout: the boot wrote the directories (%d)" % b.writes)
down()
no_writes_twice("layout, second boot", "mounted")
down()

case("a file named apps where the directory belongs")
owner = {"apps": b"not a directory\n"}
make_vendor_fat(owner, ())
b = boot()
rep = b.zv.report()
check(b.public[0] == b.zv.MOUNTED and rep["public_created"] == ["/system/assets"]
      and len(rep["public_issues"]) == 1 and "left unchanged" in rep["public_issues"][0],
      "layout conflict: assets/ created, the file apps reported and kept (%r)" % (rep,))
check(read("/system/apps") == owner["apps"], "layout conflict: the file is byte-identical")
check(not b.zv.needs_recovery() and b.zv.public_available() and not b.zv.layout_ok()
      and rep["public_layout_ok"] is False,
      "layout conflict: usable but not layout_ok, no recovery needed")
check(any("layout needs attention" in l for l in b.rc.lines()), "layout conflict: recovery report says so")
down()

# ---- media that does not mount ----
case("erased public partition")
b = no_writes_twice("erased", "corrupt")
check("erased" in b.public[1], "erased: the reason says so (%r)" % (b.public,))
check(b.zv.needs_recovery() and b.private[0] in (b.zs.MOUNTED, b.zs.FORMATTED),
      "erased: recovery needed; the private volume still mounted (%r)" % (b.private,))
refuses_public_writes(b, "erased")
down()

case("unknown data in the public partition")
for i in range(0, 64 * SECTOR, 89):
    rp2.FLASH[PUBLIC[0] + i] = (i * 37) & 0xFF
b = no_writes_twice("unknown", "corrupt")
check("no FAT volume" in b.public[1] and b.zv.report()["public_attempts"] == 1,
      "unknown: not retried, reason given (%r)" % (b.public,))
refuses_public_writes(b, "unknown")
down()

case("a boot sector with an invalid sector size")
make_vendor_fat()
rp2.FLASH[PUBLIC[0] + 11] = 0x00
rp2.FLASH[PUBLIC[0] + 12] = 0x03  # 768 bytes per sector
no_writes_twice("bad BPB", "corrupt")
down()

# ---- transient and persistent read failures ----
case("two failed reads, then the volume reads")
make_vendor_fat()
d0 = digests()
flaky_public(2)
b = boot()
check(b.public[0] == b.zv.MOUNTED and b.zv.report()["public_attempts"] == 3 and "attempt 3" in b.public[1],
      "transient: mounted on the third attempt (%r, %d hits)" % (b.public, rp2.flaky["hits"]))
check(digest(PUBLIC) == d0[0] and public_files(VENDOR_FILES) == VENDOR_FILES,
      "transient: owner files intact, nothing written to the public partition")
down()

case("reads fail on every attempt")
make_vendor_fat()
flaky_public(10 ** 6)
b = no_writes_twice("persistent EIO", "unreadable")
check("I/O error on 3 attempts" in b.public[1], "persistent EIO: three attempts, reason given (%r)" % (b.public,))
refuses_public_writes(b, "persistent EIO")
st = b.zv.retry_public(log=lambda s: None)
check(st[0] == b.zv.UNREADABLE and b.writes == 0, "persistent EIO: retry_public while it persists stays unreadable")
rp2.flaky["reads"] = 0
d0 = digests()
st = b.zv.retry_public(log=lambda s: None)
check(st[0] == b.zv.MOUNTED and public_files(VENDOR_FILES) == VENDOR_FILES and digests() == d0,
      "persistent EIO cleared: retry_public mounts with every file, nothing written (%r)" % (st,))
check(b.zv.public_available() and not b.zv.needs_recovery(), "persistent EIO cleared: public available")
down()

case("the root directory cannot be read after the mount")
make_vendor_fat()
rp2.fail_status.add(fat_root_block())
b = no_writes_twice("root directory EIO", "unreadable")
refuses_public_writes(b, "root directory EIO")
rp2.fail_status.clear()
check(b.zv.retry_public(log=lambda s: None)[0] == b.zv.MOUNTED and public_files(VENDOR_FILES) == VENDOR_FILES,
      "root directory EIO cleared: retry mounts with every file")
down()

case("garbage in the root directory")
make_vendor_fat()
root = fat_root_block() * SECTOR
for i in range(SECTOR):
    rp2.FLASH[root + i] = (i * 151 + 7) & 0xFF
priv0, tail0 = digest(PRIVATE), digest(TAIL)
try:
    b = boot()
    raised = None
except Exception as e:  # noqa: BLE001
    raised = e
check(raised is None, "garbage root: the boot does not raise (%r)" % (raised,))
print("     garbage root observed: public %r, %d writes" % (b.public, b.writes))
check(b.public[0] == b.zv.CORRUPT and b.writes == 0 and "invalid root entry" in b.public[1],
      "garbage root: entries no FAT driver writes make it corrupt, nothing written (%r)" % (b.public,))
check(digest(PRIVATE) == priv0 and digest(TAIL) == tail0, "garbage root: private and tail untouched")
down()

# ---- the private volume is legacy: S02 behaviour kept, nothing written ----
case("stock private LittleFS with a good public volume", private=False)
make_vendor_fat()
make_legacy_private()
d0 = digests()
for attempt in ("boot", "retry"):
    b = boot()
    check(b.private[0] == b.zs.UNMOUNTED and b.public[0] == b.zv.MOUNTED and b.writes == 0 and digests() == d0,
          "legacy private %s: private untouched, public mounted, nothing written (%r)" % (attempt, b.private))
check(not b.zv.private_available() and errno_of(b.zv.require_private) == ENODEV,
      "legacy private: require_private() raises ENODEV")
sel = b.st.load()
check(sel["source"] == b.st.DEFAULT and sel["foreground"] is None and "not mounted" in sel["reason"],
      "legacy private: the selection falls back to defaults (%r)" % (sel,))
check(errno_of(lambda: b.st.save("clock", None)) == ENODEV and digests() == d0,
      "legacy private: save() refuses with ENODEV, nothing written")


def stray():
    with open("/zeniba-stray", "w") as f:
        f.write("x")


check(errno_of(stray) is not None and digests() == d0, "legacy private: a stray write to / fails, nothing written")
down()

# ---- release for USB disk mode (S05) ----
case("release_public for exclusive USB disk mode")
make_vendor_fat()
b = boot()
d0 = digests()
st = b.zv.release_public()
check(st[0] == b.zv.RELEASED and not b.zv.needs_recovery(), "release: state released, not a recovery case")
refuses_public_writes(b, "released")
check(b.zv.retry_public(log=lambda s: None)[0] == b.zv.MOUNTED and digests() == d0,
      "release: retry_public mounts it again, nothing written")
down()

# ---- the confirmed format ----
case("format_public on a corrupt volume, private settings kept", private=False)
for i in range(0, 8 * SECTOR, 13):
    rp2.FLASH[PUBLIC[0] + i] = 0x5A
b = boot()
check(b.public[0] == b.zv.CORRUPT and b.private[0] == b.zs.FORMATTED, "format: corrupt public, fresh private")
check(private_names() == [], "format: writes refused under /system left the private volume empty")
b.st.save("clock", "weather")
down()
b = boot()
priv0, tail0, pub0 = digest(PRIVATE), digest(TAIL), digest(PUBLIC)
for wrong in ("", "yes", "erase public", "ERASE PRIVATE", None):
    try:
        b.zv.format_public(wrong)
        check(False, "format_public(%r) refused" % (wrong,))
    except ValueError:
        check(digests() == (pub0, priv0, tail0) and b.zv.public_state()[0] == b.zv.CORRUPT,
              "format_public(%r) refused, nothing written, state kept" % (wrong,))
st = b.zv.format_public(b.zv.CONFIRM, log=lambda s: None)
check(st[0] == b.zv.MOUNTED and sorted(os.listdir("/system")) == ["apps", "assets"],
      "format: mounted with an empty layout (%r)" % (st,))
check(digest(PRIVATE) == priv0 and digest(TAIL) == tail0, "format: private partition and reserved tail byte-identical")
sel = b.st.load()
check(sel["source"] == b.st.SAVED and (sel["foreground"], sel["worker"]) == ("clock", "weather"),
      "format: the saved selection still loads on the same boot (%r)" % (sel,))
down()
b = boot()
check(b.public[0] == b.zv.MOUNTED and b.writes == 0, "format: the next boot mounts it without writing")
sel = b.st.load()
check((sel["foreground"], sel["worker"]) == ("clock", "weather"), "format: the selection survives the reboot")
down()

case("format_public refused part-way by the flash service")
b = boot()
b.st.save("clock", None)
priv0, tail0 = digest(PRIVATE), digest(TAIL)
rp2.refuse["after"], rp2.refuse["count"] = 2, 10 ** 6
try:
    b.zv.format_public(b.zv.CONFIRM, log=lambda s: None)
    raised = None
except OSError as e:
    raised = e
rp2.refuse["count"] = 0
check(raised is not None and b.zv.public_state()[0] == b.zv.CORRUPT and "format_public failed" in b.zv.public_state()[1],
      "refused format: raises, state corrupt (%r, %r)" % (raised, b.zv.public_state()))
refuses_public_writes(b, "refused format")
check(digest(PRIVATE) == priv0 and digest(TAIL) == tail0, "refused format: private and tail untouched")
check(b.zv.format_public(b.zv.CONFIRM, log=lambda s: None)[0] == b.zv.MOUNTED, "refused format: a second call formats")
down()

case("power lost at every operation of format_public, then reboot")
# Cut power before the k-th erase or program of the format, layout included,
# for every k until a format completes before the cut.
outcomes = []
for partial in (False, True):
    for k in range(200):
        rp2.reset()
        make_private()
        make_vendor_fat()
        b = boot()
        b.st.save("clock", None)
        priv0, tail0 = digest(PRIVATE), digest(TAIL)
        rp2.cut["after"], rp2.cut["partial"] = k, partial
        try:
            b.zv.format_public(b.zv.CONFIRM, log=lambda s: None)
            ok = True
        except OSError:
            ok = False
        hit = rp2.cut["hits"] > 0
        rp2.cut["after"] = -1
        d0 = digests()
        b = boot()
        label = "cut after %d%s" % (k, " (half done)" if partial else "")
        if b.public[0] == b.zv.MOUNTED:
            names = sorted(os.listdir(b"/system"))
            old = public_files(VENDOR_FILES) == VENDOR_FILES
            new = set(names) <= {b"apps", b"assets"} and not any(os.listdir(b"/system/" + n) for n in names)
            kind = "old" if old else ("new" if new else "mixed %r" % names)
            check(old or new, "%s: the volume that mounts is the old one or the new one (%s)" % (label, kind))
        else:
            kind = b.public[0]
            check(b.writes == 0 and digests() == d0, "%s: the reboot writes nothing (%r)" % (label, b.public))
            check(b.zv.needs_recovery(), "%s: recovery offered" % label)
        outcomes.append("%d%s:%s%s" % (k, "h" if partial else "", kind, "" if hit else "(no cut)"))
        if not hit:
            break
        check(digest(PRIVATE) == priv0 and digest(TAIL) == tail0 and b.st.load()["foreground"] == "clock",
              "%s: private partition, reserved tail and selection intact" % label)
        if b.public[0] != b.zv.MOUNTED:
            check(b.zv.format_public(b.zv.CONFIRM, log=lambda s: None)[0] == b.zv.MOUNTED,
                  "%s: format_public again repairs it" % label)
        down()
check(sum(1 for o in outcomes if "no cut" in o) == 2 and any(":old" in o for o in outcomes)
      and any(":corrupt" in o for o in outcomes),
      "format cuts: every operation of the format interrupted in both modes (%d cases)" % len(outcomes))
print("     format cut outcomes: " + " ".join(outcomes))

# ---- owner names in code page 437 ----
case("owner files with non-ASCII long names, as a host writes them")
# FatFs stores these long names in UTF-16, as Windows, macOS and Linux do;
# the pinned build returns them in code page 437 (0x82 is e-acute, 0x8e is
# A-umlaut), which is not UTF-8.
CP437 = {
    b"caf\x82.txt": b"owner text\n",
    b"apps/\x8epfel/main.py": b"print('apfel')\n",
    b"assets/r\x82sum\x82.bin": bytes(range(200)),
    b"secrets.py": VENDOR_FILES["secrets.py"],
}
raw_files("fat", PUBLIC[0], PUBLIC[1], CP437, (b"apps", b"apps/\x8epfel", b"assets"))
d0 = digests()
b = boot()
names0 = owner_names()
check(b.public[0] == b.zv.MOUNTED and b.writes == 0 and digests() == d0 and b.zv.layout_ok(),
      "CP437 names: mounted and layout_ok, nothing written (%r, %d)" % (b.public, b.writes))
check(dict(n for n in names0 if not isinstance(n[1], str)) == {b"/system/" + k: v for k, v in CP437.items()},
      "CP437 names: every owner name and its bytes preserved")
try:
    os.listdir("/system")
    text = "ok"
except UnicodeError:
    text = "UnicodeError"
check(text == "UnicodeError", "CP437 names: a text listing raises UnicodeError on the pinned build (%s)" % text)
down()
b = boot()
check(b.writes == 0 and owner_names() == names0, "CP437 names: the second boot sees the same names")
down()

# ---- interrupts: /system never left open ----


def guarded_after(b, label, priv_names0, priv0):
    where = at_system(b)
    check(where in ("fat", "placeholder"), "%s: /system holds the FAT or the placeholder (%s)" % (label, where))
    if where == "placeholder":
        check(errno_of(lambda: open("/system/wifi.json", "w")) == ENODEV
              and errno_of(lambda: os.mkdir("/system/apps")) == ENODEV,
              "%s: writes under /system refused" % label)
        check(b.zv.needs_recovery() or b.zv.public_state()[0] == b.zv.RELEASED,
              "%s: the state says the volume is not usable (%r)" % (label, b.zv.public_state()))
    check(digest(PRIVATE) == priv0 and private_names() == priv_names0,
          "%s: private volume byte-identical, no new entries" % label)


case("Ctrl-C while the boot mounts the private volume")
make_vendor_fat()
make_private({"keep.txt": b"mine"})
pn0, p0 = private_names(), digest(PRIVATE)
rp2.inject.update(after=0, times=1, exc=KeyboardInterrupt())
try:
    b = boot()
    raised = None
except KeyboardInterrupt as e:
    raised = e
# boot() raised, so take the modules the interrupted boot imported.
b = Boot()
b.zv = sys.modules["zeniba_volumes"]
check(raised is not None, "boot interrupted in the private mount: KeyboardInterrupt propagates")
guarded_after(b, "boot interrupted in the private mount", pn0, p0)
check(at_system(b) == "fat" and public_files(VENDOR_FILES) == VENDOR_FILES,
      "boot interrupted in the private mount: the public volume is still mounted (%s)" % at_system(b))
down()

for mode in ("read", "write"):
    case("Ctrl-C at every %s of a public retry" % mode)
    count = 0
    for k in range(60):
        rp2.reset()
        make_private({"keep.txt": b"mine"})
        make_vendor_fat()
        b = boot()
        b.zv.release_public()
        if mode == "write":
            # While released, a host leaves a volume without the layout
            # directories: the retry creates them.
            make_vendor_fat({"secrets.py": VENDOR_FILES["secrets.py"]}, ())
        pn0, p0 = private_names(), digest(PRIVATE)
        if mode == "read":
            rp2.inject.update(after=k, times=1, exc=KeyboardInterrupt())
        else:
            rp2.interrupt.update(after=k, exc=KeyboardInterrupt(), hits=0)
        try:
            b.zv.retry_public(log=lambda s: None)
            raised = False
        except KeyboardInterrupt:
            raised = True
        rp2.inject.update(after=-1, times=0)
        rp2.interrupt["after"] = -1
        label = "retry interrupted at %s %d" % (mode, k)
        guarded_after(b, label, pn0, p0)
        if raised:
            count += 1
            st = b.zv.retry_public(log=lambda s: None)
            check(st[0] in (b.zv.MOUNTED, b.zv.CORRUPT), "%s: a second retry gives a defined state (%r)" % (label, st))
        down()
        if not raised:
            break
    print("     retry interrupted at each of %d %ss" % (count, mode))
    check(count >= 2, "public retry: interrupted at each of its %d %ss" % (count, mode))

case("Ctrl-C at every write of format_public, through the recovery console")
outcomes = []
for k in range(200):
    rp2.reset()
    make_private({"keep.txt": b"mine"})
    make_vendor_fat()
    b = boot()
    b.st.save("clock", "weather")
    pn0, p0 = private_names(), digest(PRIVATE)
    answers = ["p", "ERASE PUBLIC", "q"]
    rp2.interrupt.update(after=k, exc=KeyboardInterrupt(), hits=0)
    try:
        b.rc.menu(read=lambda prompt="": answers.pop(0), log=lambda s: None)
        raised = False
    except KeyboardInterrupt:
        raised = True
    rp2.interrupt["after"] = -1
    label = "format interrupted at write %d" % k
    guarded_after(b, label, pn0, p0)
    if raised:
        check(b.zv.public_state()[0] in (b.zv.UNMOUNTED, b.zv.MOUNTED), "%s: state %r" % (label, b.zv.public_state()))
        check(b.zv.format_public(b.zv.CONFIRM, log=lambda s: None)[0] == b.zv.MOUNTED,
              "%s: format_public again succeeds" % label)
    check((b.st.load()["foreground"], b.st.load()["worker"]) == ("clock", "weather"), "%s: selection intact" % label)
    down()
    outcomes.append(k)
    if not raised:
        break
check(len(outcomes) > 5, "format: interrupted at each of its %d writes" % (len(outcomes) - 1))

# ---- the S05 entry contract: release before any mount ----
# ---- the canonical names with FAT case semantics ----


def entries(path=b"/system"):
    return sorted((e[0], e[1]) for e in os.ilistdir(path))


for apps, assets in ((b"Apps", b"Assets"), (b"APPS", b"ASSETS"), (b"aPpS", b"AsSeTs")):
    label = "layout named %s/%s" % (apps.decode(), assets.decode())
    case(label)
    files = {
        apps + b"/clock/main.py": b"print('clock')\n",
        assets + b"/font.af": b"\x01\x02" * 500,
        b"secrets.py": VENDOR_FILES["secrets.py"],
    }
    raw_files("fat", PUBLIC[0], PUBLIC[1], files, (apps, apps + b"/clock", assets))
    d0 = digests()
    for attempt in ("boot", "second boot"):
        b = boot()
        rep = b.zv.report()
        check(b.public[0] == b.zv.MOUNTED and rep["public_attempts"] == 1 and rep["public_created"] == []
              and b.zv.layout_ok() and not b.zv.needs_recovery(),
              "%s, %s: mounted on the first attempt, layout_ok, nothing created (%r)" % (label, attempt, rep))
        check(b.writes == 0 and digests() == d0, "%s, %s: nothing written" % (label, attempt))
        check(sorted(n for n, _k in entries()) == sorted([apps, assets, b"secrets.py"]),
              "%s, %s: the names are kept as stored" % (label, attempt))
        check(os.listdir(b"/system/apps") == [b"clock"] and read("/system/apps/clock/main.py") == files[apps + b"/clock/main.py"],
              "%s, %s: APPS_DIR reaches the folder whatever its case" % (label, attempt))
        check(not any("layout needs attention" in l for l in b.rc.lines()), "%s: recovery reports nothing to do" % label)
        down()

case("files named APPS and Assets where the directories belong")
files = {b"APPS": b"a file\n", b"Assets": b"another file\n"}
raw_files("fat", PUBLIC[0], PUBLIC[1], files, ())
d0 = digests()
b = boot()
rep = b.zv.report()
check(b.public[0] == b.zv.MOUNTED and rep["public_created"] == [] and len(rep["public_issues"]) == 2
      and all("left unchanged" in i for i in rep["public_issues"]),
      "same-name files: both reported, nothing created (%r)" % (rep,))
check(b.writes == 0 and digests() == d0 and read(b"/system/APPS") == files[b"APPS"]
      and read(b"/system/Assets") == files[b"Assets"], "same-name files: nothing written, bytes kept")
check(not b.zv.layout_ok() and not b.zv.needs_recovery(), "same-name files: usable, not layout_ok")
down()

case("an unreadable root directory with mixed-case layout names")
raw_files("fat", PUBLIC[0], PUBLIC[1], {b"Apps/x.py": b"x\n"}, (b"Apps", b"ASSETS"))
rp2.fail_status.add(fat_root_block())
no_writes_twice("mixed-case root EIO", "unreadable")
rp2.fail_status.clear()
down()

case("a long name with DEL (0x7f)")
# FatFs refuses to create such a name, but Windows writes it and FAT allows
# it in long names. Make one by editing a long-name entry in place.
raw_files("fat", PUBLIC[0], PUBLIC[1], {b"xQy.txt": b"del\n", b"secrets.py": b"s\n"}, (b"apps", b"assets"))
root = fat_root_block() * SECTOR
patched = 0
for e in range(root, root + SECTOR, 32):
    if rp2.FLASH[e + 11] == 0x0F:
        # Long-name characters are UTF-16 starting at byte 1 of the entry.
        for o in range(e + 1, e + 32, 2):
            if rp2.FLASH[o] == ord("Q") and rp2.FLASH[o + 1] == 0:
                rp2.FLASH[o] = 0x7F
                patched += 1
check(patched == 1, "DEL: one long-name character patched")
d0 = digests()
b = boot()
check(b.public[0] == b.zv.MOUNTED and b.writes == 0 and digests() == d0 and b.zv.layout_ok(),
      "DEL: mounted, nothing written (%r)" % (b.public,))
check(b"x\x7fy.txt" in [n for n, _k in entries()], "DEL: the name is listed as stored (%r)" % (entries(),))
down()

# ---- interrupts already pending when a transition starts ----


def pending_kbd(b):
    """A Ctrl-C that arrived before the call is raised at its first check,
    here at the call that would turn interrupts off."""
    def kbd(c):
        if c == -1:
            raise KeyboardInterrupt
    b.zv._kbd_intr = kbd


for name in ("retry_public", "release_public", "format_public"):
    case("an interrupt pending when %s starts" % name)
    make_vendor_fat()
    b = boot()
    if name == "retry_public":
        b.zv.release_public()
    before = at_system(b)
    pn0, p0, d0 = private_names(), digest(PRIVATE), digests()
    pending_kbd(b)
    try:
        if name == "format_public":
            b.zv.format_public(b.zv.CONFIRM, log=lambda s: None)
        else:
            getattr(b.zv, name)()
        raised = False
    except KeyboardInterrupt:
        raised = True
    check(raised and at_system(b) == before and digests() == d0,
          "%s: the interrupt propagates, /system as before (%s), nothing written" % (name, at_system(b)))
    guarded_after(b, name + " with a pending interrupt", pn0, p0)
    down()

case("an interrupt after the private mount, with a system directory on the private volume", private=False)
make_vendor_fat()
raw_files("lfs", PRIVATE[0], PRIVATE[1], {"system/wifi.json": b"private copy\n"}, ("system",))
pn0, p0 = private_names(), digest(PRIVATE)
calls = []


def interrupt_after_private_mount(b):
    real = b.zs.mount_boot

    def mount_boot(*a, **k):
        real(*a, **k)
        raise KeyboardInterrupt

    b.zs.mount_boot = mount_boot

    def public_mount_boot(*a, **k):
        # A second interrupt, raised as the call to the public mount is
        # made: before any of its code, its try clause included, runs.
        calls.append("public")
        raise KeyboardInterrupt

    b.zv.mount_boot = public_mount_boot


try:
    boot(interrupt_after_private_mount)
    raised = False
except KeyboardInterrupt:
    raised = True
b = harness.last[0]
check(raised and b.zs.private_state()[0] == b.zs.MOUNTED and calls == ["public"],
      "private mounted, then the boot was interrupted twice, the second time on entering the public mount")
check(at_system(b) == "placeholder", "/system is the placeholder, not the private system directory (%s)" % at_system(b))
check(errno_of(lambda: open("/system/wifi.json")) == ENODEV
      and errno_of(lambda: open("/system/wifi.json", "w")) == ENODEV,
      "reads and writes of /system/wifi.json are refused")
check(digest(PRIVATE) == p0 and private_names() == pn0, "the private system directory is untouched")
down()

case("the boot leaves Ctrl-C off")
make_vendor_fat()
calls = []


def record_kbd(b):
    b.zv._kbd_intr = calls.append


b = boot(record_kbd)
check(calls and 3 not in calls, "public transitions during the boot never turn Ctrl-C on (%r)" % calls)
calls[:] = []
b.zv.retry_public(log=lambda s: None)
b.zv.release_public()
check(calls[-1] == 3, "after the boot a transition restores Ctrl-C (%r)" % calls)
down()

case("release_public on a cold boot, before the public mount")
make_vendor_fat()
make_private({"keep.txt": b"mine"})
pn0, p0, d0 = private_names(), digest(PRIVATE), digests()
down()
b = fresh()
for p in [p for _f, p in vfs.mount()]:
    vfs.umount(p)
b.zs.mount_boot(log=lambda s: None)
check(at_system(b) == "none", "cold: before release nothing is at /system (the hazard)")
st = b.zv.release_public()
check(st[0] == b.zv.RELEASED and at_system(b) == "placeholder", "cold: release_public installs the placeholder (%r)" % (st,))
for path in ("/system/wifi.json", "/system/apps/x.py"):
    check(errno_of(lambda: open(path, "w")) == ENODEV, "cold: open(%r, 'w') refused" % path)
check(errno_of(lambda: os.mkdir("/system")) is not None, "cold: mkdir /system on the private volume refused")
check(b.zv.release_public()[0] == b.zv.RELEASED and at_system(b) == "placeholder", "cold: a second release is harmless")
check(digests() == d0 and private_names() == pn0, "cold: nothing written anywhere, private unchanged")
check(b.zv.retry_public(log=lambda s: None)[0] == b.zv.MOUNTED, "cold: retry_public mounts the volume afterwards")
down()

finish("public_mount")
